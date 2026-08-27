import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, session, abort
from werkzeug.utils import secure_filename
from .utils import classes_ordonnees, professeurs_annee_active, matieres_annee_active, trimestres_annee_active, eleves_annee_active, appartient_a_annee_active, niveaux_ordonnes, creer_niveaux_canoniques
from .models import (
    db, Classe, Niveau, Matiere, Professeur, Affectation, Eleve, Trimestre, AuditLog, Utilisateur,
    Etablissement, Note, EmploiDuTemps, AbsenceProfesseur, ContactParent, Assiduite, Paiement,
    AnneeScolaire, FraisScolarite, JournalConnexion,
)
from .auth import role_required, role_required_any
from .annee import annee_active, annee_active_id, nouvelle_annee_scolaire, verifier_fin_annee, copier_professeurs_et_matieres, annees_archivees
from .securite_connexion import deverrouiller_manuellement
from .api_auth import revoquer_tous_les_jetons
from .calculs import (
    classement_dense_rank, resultats_classe, moyennes_par_matiere,
    heures_absence, note_conduite_auto,
    fiche_verification_moyennes, fiche_verification_moyenne_annuelle,
    taux_reussite_par_sexe, taux_reussite_ecole, taux_reussite_annuel_ecole,
)
from .scolarite import generer_numero_recu, verifier_droit_bulletin

bp = Blueprint("admin", __name__, url_prefix="/admin")

EXTENSIONS_AUTORISEES = {"png", "jpg", "jpeg", "gif", "webp"}

# Signatures binaires (en-tête réel du fichier) des formats autorisés —
# vérifiées EN PLUS de l'extension déclarée. Se fier uniquement au nom
# du fichier permettrait d'enregistrer sous static/uploads/ n'importe
# quel contenu (HTML, script...) simplement renommé en .png : peu
# exploitable ici (les fichiers statiques ne sont jamais exécutés côté
# serveur, et X-Content-Type-Options: nosniff, posé par Talisman,
# empêche déjà le navigateur de réinterpréter le contenu), mais autant
# ne pas compter sur un seul mécanisme de défense pour ça.
_SIGNATURES_IMAGE = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"RIFF", "webp"),  # RIFF....WEBP — préfixe suffisant pour distinguer d'un non-RIFF
)


def _extension_valide(nom_fichier):
    return "." in nom_fichier and nom_fichier.rsplit(".", 1)[1].lower() in EXTENSIONS_AUTORISEES


def _contenu_image_valide(fichier):
    """Vérifie que le CONTENU réel du fichier commence bien par la signature
    binaire d'un des formats image autorisés, indépendamment de son nom."""
    entete = fichier.stream.read(16)
    fichier.stream.seek(0)  # remettre le curseur au début avant fichier.save()
    return any(entete.startswith(signature) for signature, _ in _SIGNATURES_IMAGE)


def _enregistrer_image(fichier, prefixe):
    """Sauvegarde une image envoyée dans static/uploads et retourne son chemin web."""
    nom = secure_filename(fichier.filename)
    if not nom or not _extension_valide(nom) or not _contenu_image_valide(fichier):
        return None
    dossier = Path(current_app.root_path) / "static" / "uploads"
    dossier.mkdir(parents=True, exist_ok=True)
    horodatage = datetime.now().strftime("%Y%m%d%H%M%S")
    nom_final = f"{prefixe}_{horodatage}_{nom}"
    fichier.save(dossier / nom_final)
    return f"uploads/{nom_final}"


@bp.route("/")
@role_required("admin")
def tableau_de_bord():
    annee_id = annee_active_id()

    nb_eleves = Eleve.query.filter_by(annee_scolaire_id=annee_id).count()
    nb_garcons = Eleve.query.filter_by(annee_scolaire_id=annee_id, sexe="M").count()
    nb_filles = Eleve.query.filter_by(annee_scolaire_id=annee_id, sexe="F").count()
    classes = Classe.query.filter_by(annee_scolaire_id=annee_id).order_by(Classe.nom).all()

    trimestres = trimestres_annee_active()
    # Le "trimestre actif" retenu pour les indicateurs du tableau de bord :
    # le plus récent de l'année en cours (comme ailleurs dans l'appli).
    trimestre_actif = trimestres[-1] if trimestres else None

    nb_notes_saisies = 0
    reussite = None
    alertes = []
    if trimestre_actif:
        nb_notes_saisies = Note.query.filter_by(trimestre_id=trimestre_actif.id).count()
        reussite = taux_reussite_ecole(trimestre_actif.id)

        # Alertes intelligentes construites à partir des données réelles,
        # limitées à quelques éléments pour rester lisibles : chaque
        # alerte renvoie directement vers le module concerné.
        classes_sans_saisie = []
        eleves_en_difficulte = []
        for classe in classes:
            classement = classement_dense_rank(classe.id, trimestre_actif.id)
            if not classement:
                continue
            notes_classe = Note.query.join(Eleve).filter(
                Eleve.classe_id == classe.id, Note.trimestre_id == trimestre_actif.id
            ).count()
            if notes_classe == 0:
                classes_sans_saisie.append(classe)
            for ligne in classement:
                if ligne["moyenne"] < 10:
                    eleves_en_difficulte.append((ligne["eleve"], classe, ligne["moyenne"]))

        for classe in classes_sans_saisie[:4]:
            alertes.append({
                "texte": f"Aucune note saisie dans {classe.nom} ce trimestre",
                "url": url_for("admin.eleves", classe_id=classe.id),
                "gravite": "attention",
            })
        eleves_en_difficulte.sort(key=lambda t: t[2])
        for eleve, classe, moyenne in eleves_en_difficulte[:5]:
            alertes.append({
                "texte": f"{eleve.nom} {eleve.prenoms} ({classe.nom}) — moyenne {moyenne:.2f}/20",
                "url": url_for("admin.eleves", q=eleve.nom),
                "gravite": "danger",
            })

    # Activité récente : dernières écritures d'audit, reformulées en
    # phrases lisibles selon la table concernée.
    LIBELLES_TABLE = {
        "eleve": "une fiche élève", "classe": "une classe", "professeur": "un professeur",
        "affectation": "une affectation", "note": "une note", "matiere": "une matière",
        "etablissement": "les informations de l'établissement",
    }
    derniers_logs = AuditLog.query.order_by(AuditLog.date.desc()).limit(6).all()
    activites = []
    for log in derniers_logs:
        activites.append({
            "texte": f"Modification de {log.champ} sur {LIBELLES_TABLE.get(log.table_cible, log.table_cible)}",
            "auteur": log.auteur.nom_affiche() if log.auteur else "Système",
            "date": log.date,
        })

    stats = {
        "nb_eleves": nb_eleves,
        "nb_garcons": nb_garcons,
        "nb_filles": nb_filles,
        "nb_classes": len(classes),
        "nb_professeurs": Professeur.query.filter_by(annee_scolaire_id=annee_id).count(),
        "nb_matieres": Matiere.query.filter_by(annee_scolaire_id=annee_id).count(),
        "nb_notes_saisies": nb_notes_saisies,
        "taux_reussite": reussite["taux"] if reussite else None,
        "nb_admis": reussite["admis"] if reussite else None,
        "nb_en_difficulte": (reussite["effectif"] - reussite["admis"]) if reussite else None,
    }
    return render_template(
        "admin/tableau_de_bord.html", stats=stats,
        trimestre_actif=trimestre_actif, alertes=alertes, activites=activites,
        annee=annee_active(), fin_annee_proche=verifier_fin_annee(),
    )


# --------------------------- Niveaux & classes ---------------------------
@bp.route("/classes", methods=["GET", "POST"])
@role_required("admin")
def classes():
    if request.method == "POST":
        niveau_nom = request.form["niveau"].strip()
        classe_nom = request.form["nom"].strip()
        niveau = Niveau.query.filter_by(nom=niveau_nom).first()
        if not niveau:
            # Ne devrait plus arriver (le formulaire propose désormais une
            # liste fermée des 7 niveaux), mais filet de sécurité si une
            # valeur inattendue est postée directement.
            niveau = Niveau(nom=niveau_nom)
            db.session.add(niveau)
            db.session.flush()
        db.session.add(Classe(nom=classe_nom, niveau_id=niveau.id))
        db.session.commit()
        flash("Classe créée.", "success")
        return redirect(url_for("admin.classes"))
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()
    trimestre_actif = trimestres[-1] if trimestres else None

    # Petites statistiques par classe (garçons/filles, moyenne, taux de
    # réussite) affichées dans le tableau — calculées à partir du même
    # classement que celui utilisé pour les bulletins, donc toujours
    # cohérentes avec le reste de l'application.
    stats_par_classe = {}
    for c in classes:
        garcons = sum(1 for e in c.eleves if e.sexe == "M")
        filles = sum(1 for e in c.eleves if e.sexe == "F")
        moyenne_classe, taux_reussite = None, None
        if trimestre_actif:
            classement = classement_dense_rank(c.id, trimestre_actif.id)
            if classement:
                moyennes = [l["moyenne"] for l in classement]
                moyenne_classe = round(sum(moyennes) / len(moyennes), 2)
                taux_reussite = round(100 * sum(1 for m in moyennes if m >= 10) / len(moyennes), 1)
        stats_par_classe[c.id] = {
            "garcons": garcons, "filles": filles,
            "moyenne": moyenne_classe, "taux_reussite": taux_reussite,
        }

    return render_template(
        "admin/classes.html", classes=classes, niveaux=niveaux_ordonnes(),
        stats_par_classe=stats_par_classe, trimestre_actif=trimestre_actif,
    )


@bp.route("/classes/<int:classe_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_classe(classe_id):
    """
    Renommer une classe ou changer son niveau. Réservé à l'administrateur
    (comme toute modification de classe) — les comptes du portail
    Direction et la secrétaire n'ont accès qu'à la consultation.
    """
    classe = Classe.query.get_or_404(classe_id)
    if not appartient_a_annee_active(classe):
        flash("Cette classe appartient à une année scolaire archivée : elle ne peut plus être modifiée.", "danger")
        return redirect(url_for("admin.classes"))

    niveau_nom = request.form["niveau"].strip()
    classe_nom = request.form["nom"].strip()
    niveau = Niveau.query.filter_by(nom=niveau_nom).first()
    if not niveau:
        niveau = Niveau(nom=niveau_nom)
        db.session.add(niveau)
        db.session.flush()

    doublon = Classe.query.filter(
        Classe.nom == classe_nom, Classe.annee_scolaire_id == classe.annee_scolaire_id, Classe.id != classe.id
    ).first()
    if doublon:
        flash(f"Une classe « {classe_nom} » existe déjà pour cette année scolaire.", "danger")
        return redirect(url_for("admin.classes"))

    classe.nom = classe_nom
    classe.niveau_id = niveau.id
    db.session.commit()
    flash("Classe mise à jour.", "success")
    return redirect(url_for("admin.classes"))


@bp.route("/classes/<int:classe_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_classe(classe_id):
    """
    Supprime une classe — uniquement si elle est vide de tout ce qui en
    dépend (élèves, affectations, emploi du temps, frais de scolarité),
    pour ne jamais perdre de données par accident. Réservé à
    l'administrateur.
    """
    classe = Classe.query.get_or_404(classe_id)
    if not appartient_a_annee_active(classe):
        flash("Cette classe appartient à une année scolaire archivée : elle ne peut plus être supprimée.", "danger")
        return redirect(url_for("admin.classes"))

    if Eleve.query.filter_by(classe_id=classe.id).first():
        flash(
            f"Impossible de supprimer « {classe.nom} » : elle contient encore des élèves. "
            "Retire ou déplace d'abord tous ses élèves.",
            "danger",
        )
        return redirect(url_for("admin.classes"))

    if Affectation.query.filter_by(classe_id=classe.id).first():
        flash(
            f"Impossible de supprimer « {classe.nom} » : elle a encore des affectations "
            "(professeur/matière). Retire-les d'abord (page Affectations).",
            "danger",
        )
        return redirect(url_for("admin.classes"))

    if EmploiDuTemps.query.filter_by(classe_id=classe.id).first():
        flash(
            f"Impossible de supprimer « {classe.nom} » : son emploi du temps n'est pas vide. "
            "Retire d'abord ses créneaux.",
            "danger",
        )
        return redirect(url_for("admin.classes"))

    if FraisScolarite.query.filter_by(classe_id=classe.id).first():
        flash(
            f"Impossible de supprimer « {classe.nom} » : des frais de scolarité lui sont "
            "associés. Contacte l'équipe technique si cette classe ne doit vraiment plus exister.",
            "danger",
        )
        return redirect(url_for("admin.classes"))

    db.session.delete(classe)
    db.session.commit()
    flash("Classe supprimée.", "success")
    return redirect(url_for("admin.classes"))


# ------------------------------- Matières ---------------------------------
@bp.route("/matieres", methods=["GET", "POST"])
@role_required("admin")
def matieres():
    if request.method == "POST":
        db.session.add(Matiere(
            nom=request.form["nom"].strip(),
            coefficient=float(request.form["coefficient"]),
            groupe=request.form["groupe"],
        ))
        db.session.commit()
        flash("Matière créée.", "success")
        return redirect(url_for("admin.matieres"))
    return render_template("admin/matieres.html", matieres=matieres_annee_active())


# ------------------------------ Professeurs --------------------------------
@bp.route("/professeurs", methods=["GET", "POST"])
@role_required("admin")
def professeurs():
    if request.method == "POST":
        identifiant = request.form["identifiant"].strip()
        if Utilisateur.query.filter_by(identifiant=identifiant).first():
            flash(f"L'identifiant « {identifiant} » est déjà utilisé. Choisis-en un autre.", "danger")
            return redirect(url_for("admin.professeurs"))

        prof = Professeur(nom=request.form["nom"].strip(), prenoms=request.form.get("prenoms", "").strip())
        utilisateur = Utilisateur(identifiant=identifiant, role="professeur")
        try:
            utilisateur.set_password(request.form["mot_de_passe"])
        except ValueError as erreur:
            flash(str(erreur), "danger")
            return redirect(url_for("admin.professeurs"))

        db.session.add(prof)
        db.session.flush()
        utilisateur.professeur_id = prof.id
        db.session.add(utilisateur)
        db.session.commit()
        flash("Professeur créé avec ses identifiants.", "success")
        return redirect(url_for("admin.professeurs"))
    professeurs = professeurs_annee_active()
    comptes_par_prof = {
        u.professeur_id: u
        for u in Utilisateur.query.filter(Utilisateur.professeur_id.in_([p.id for p in professeurs])).all()
    } if professeurs else {}
    affectations_par_prof = {}
    for aff in Affectation.query.filter(Affectation.professeur_id.in_([p.id for p in professeurs]), Affectation.active == True).all():
        affectations_par_prof.setdefault(aff.professeur_id, []).append(aff)
    return render_template(
        "admin/professeurs.html", professeurs=professeurs,
        comptes_par_prof=comptes_par_prof, affectations_par_prof=affectations_par_prof,
    )


@bp.route("/professeurs/<int:professeur_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_professeur(professeur_id):
    prof = Professeur.query.get_or_404(professeur_id)
    if not appartient_a_annee_active(prof):
        abort(404)
    prof.nom = request.form["nom"].strip()
    prof.prenoms = request.form.get("prenoms", "").strip()
    db.session.commit()
    flash("Professeur mis à jour.", "success")
    return redirect(url_for("admin.professeurs"))


@bp.route("/professeurs/<int:professeur_id>/identifiants", methods=["POST"])
@role_required("admin")
def reinitialiser_identifiants(professeur_id):
    prof = Professeur.query.get_or_404(professeur_id)
    if not appartient_a_annee_active(prof):
        abort(404)
    utilisateur = Utilisateur.query.filter_by(professeur_id=prof.id).first()
    if not utilisateur:
        flash("Aucun compte de connexion trouvé pour ce professeur.", "danger")
        return redirect(url_for("admin.professeurs"))

    nouvel_identifiant = request.form.get("identifiant", "").strip()
    nouveau_mot_de_passe = request.form.get("mot_de_passe", "").strip()

    if nouvel_identifiant and nouvel_identifiant != utilisateur.identifiant:
        if Utilisateur.query.filter(Utilisateur.identifiant == nouvel_identifiant,
                                     Utilisateur.id != utilisateur.id).first():
            flash(f"L'identifiant « {nouvel_identifiant} » est déjà utilisé.", "danger")
            return redirect(url_for("admin.professeurs"))
        utilisateur.identifiant = nouvel_identifiant

    if nouveau_mot_de_passe:
        try:
            utilisateur.set_password(nouveau_mot_de_passe)
        except ValueError as erreur:
            flash(str(erreur), "danger")
            return redirect(url_for("admin.professeurs"))

    db.session.commit()
    flash(f"Identifiants de {prof.nom_complet()} mis à jour.", "success")
    return redirect(url_for("admin.professeurs"))


@bp.route("/professeurs/<int:professeur_id>/basculer-actif", methods=["POST"])
@role_required("admin")
def basculer_actif_professeur(professeur_id):
    prof = Professeur.query.get_or_404(professeur_id)
    if not appartient_a_annee_active(prof):
        abort(404)
    utilisateur = Utilisateur.query.filter_by(professeur_id=prof.id).first()
    if not utilisateur:
        flash("Aucun compte de connexion trouvé pour ce professeur.", "danger")
        return redirect(url_for("admin.professeurs"))

    utilisateur.actif = not utilisateur.actif
    db.session.commit()

    if not utilisateur.actif:
        # Un compte désactivé ne doit plus pouvoir envoyer de nouvelles
        # données depuis son téléphone, même s'il a encore un jeton
        # d'accès mobile valide — on révoque donc immédiatement toutes ses
        # sessions mobiles ouvertes (section 30 du cahier des charges).
        revoquer_tous_les_jetons(utilisateur)
        flash(f"Compte de {prof.nom_complet()} désactivé — accès web et mobile coupés immédiatement.", "success")
    else:
        flash(f"Compte de {prof.nom_complet()} réactivé.", "success")
    return redirect(url_for("admin.professeurs"))


@bp.route("/professeurs/<int:professeur_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_professeur(professeur_id):
    prof = Professeur.query.get_or_404(professeur_id)
    if not appartient_a_annee_active(prof):
        abort(404)
    affectations_prof = Affectation.query.filter_by(professeur_id=prof.id).all()

    for aff in affectations_prof:
        if Note.query.filter_by(affectation_id=aff.id).first():
            flash(
                f"Impossible de supprimer {prof.nom_complet()} : des notes existent déjà pour "
                f"« {aff.matiere.nom} — {aff.classe.nom} ». Retire d'abord ces notes, ou réaffecte "
                "cette matière à un autre professeur sans supprimer celui-ci.",
                "danger",
            )
            return redirect(url_for("admin.professeurs"))

    EmploiDuTemps.query.filter_by(professeur_id=prof.id).delete()
    AbsenceProfesseur.query.filter_by(professeur_id=prof.id).delete()
    Affectation.query.filter_by(professeur_id=prof.id).delete()
    Utilisateur.query.filter_by(professeur_id=prof.id).delete()
    db.session.delete(prof)
    db.session.commit()
    flash("Professeur supprimé.", "success")
    return redirect(url_for("admin.professeurs"))


# ------------------------- Portail Direction (directeur / censeur / chef) -------------------------
ROLES_DIRECTION = {
    "directeur": "Directeur",
    "censeur": "Censeur",
    "chef_etablissement": "Chef d'établissement",
    "secretaire": "Secrétaire",
}


@bp.route("/direction", methods=["GET", "POST"])
@role_required("admin")
def direction():
    if request.method == "POST":
        identifiant = request.form["identifiant"].strip()
        if Utilisateur.query.filter_by(identifiant=identifiant).first():
            flash(f"L'identifiant « {identifiant} » est déjà utilisé. Choisis-en un autre.", "danger")
            return redirect(url_for("admin.direction"))

        utilisateur = Utilisateur(
            identifiant=identifiant,
            role=request.form["role"],
            nom=request.form["nom"].strip(),
        )
        try:
            utilisateur.set_password(request.form["mot_de_passe"])
        except ValueError as erreur:
            flash(str(erreur), "danger")
            return redirect(url_for("admin.direction"))
        db.session.add(utilisateur)
        db.session.commit()
        flash("Compte créé.", "success")
        return redirect(url_for("admin.direction"))

    comptes = Utilisateur.query.filter(Utilisateur.role.in_(ROLES_DIRECTION.keys())).all()
    return render_template("admin/direction.html", comptes=comptes, roles=ROLES_DIRECTION)


@bp.route("/direction/<int:utilisateur_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_direction(utilisateur_id):
    utilisateur = Utilisateur.query.get_or_404(utilisateur_id)
    utilisateur.nom = request.form["nom"].strip()
    utilisateur.role = request.form["role"]
    db.session.commit()
    flash("Compte mis à jour.", "success")
    return redirect(url_for("admin.direction"))


@bp.route("/direction/<int:utilisateur_id>/identifiants", methods=["POST"])
@role_required("admin")
def reinitialiser_identifiants_direction(utilisateur_id):
    utilisateur = Utilisateur.query.get_or_404(utilisateur_id)
    nouvel_identifiant = request.form.get("identifiant", "").strip()
    nouveau_mot_de_passe = request.form.get("mot_de_passe", "").strip()

    if nouvel_identifiant and nouvel_identifiant != utilisateur.identifiant:
        if Utilisateur.query.filter(Utilisateur.identifiant == nouvel_identifiant,
                                     Utilisateur.id != utilisateur.id).first():
            flash(f"L'identifiant « {nouvel_identifiant} » est déjà utilisé.", "danger")
            return redirect(url_for("admin.direction"))
        utilisateur.identifiant = nouvel_identifiant

    if nouveau_mot_de_passe:
        try:
            utilisateur.set_password(nouveau_mot_de_passe)
        except ValueError as erreur:
            flash(str(erreur), "danger")
            return redirect(url_for("admin.direction"))

    db.session.commit()
    flash(f"Identifiants de {utilisateur.nom_affiche()} mis à jour.", "success")
    return redirect(url_for("admin.direction"))


@bp.route("/direction/<int:utilisateur_id>/basculer-actif", methods=["POST"])
@role_required("admin")
def basculer_actif_direction(utilisateur_id):
    utilisateur = Utilisateur.query.get_or_404(utilisateur_id)
    utilisateur.actif = not utilisateur.actif
    db.session.commit()

    if not utilisateur.actif:
        revoquer_tous_les_jetons(utilisateur)
        flash(f"Compte de {utilisateur.nom_affiche()} désactivé — accès coupé immédiatement.", "success")
    else:
        flash(f"Compte de {utilisateur.nom_affiche()} réactivé.", "success")
    return redirect(url_for("admin.direction"))


@bp.route("/direction/<int:utilisateur_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_direction(utilisateur_id):
    utilisateur = Utilisateur.query.get_or_404(utilisateur_id)
    db.session.delete(utilisateur)
    db.session.commit()
    flash("Compte supprimé.", "success")
    return redirect(url_for("admin.direction"))


# ------------------------------- Affectations -------------------------------
@bp.route("/affectations", methods=["GET", "POST"])
@role_required("admin")
def affectations():
    if request.method == "POST":
        # classe_id / matiere_id / professeur_id arrivent du formulaire HTML
        # sous forme de chaînes de caractères (attributs value des <option>).
        # Les colonnes correspondantes (Affectation.classe_id, matiere_id,
        # professeur_id) sont des Integer côté modèle ET côté PostgreSQL :
        # on les convertit donc explicitement en int ici, avant toute
        # utilisation dans une requête, pour éviter que le pilote pg8000
        # ne les lie comme VARCHAR (comparaison INTEGER = VARCHAR rejetée
        # par PostgreSQL : "operator does not exist: integer = character
        # varying").
        classe_id = int(request.form["classe_id"])
        matiere_id = int(request.form["matiere_id"])
        professeur_id_brut = request.form.get("professeur_id") or None
        professeur_id = int(professeur_id_brut) if professeur_id_brut else None
        coefficient = float(request.form["coefficient"])

        # Une matière peut déjà être « activée » pour cette classe (via
        # Paramètres > Matières par classe) sans professeur assigné : dans
        # ce cas on complète la ligne existante au lieu d'en créer une
        # seconde (la contrainte classe+matière est unique).
        affectation = Affectation.query.filter_by(classe_id=classe_id, matiere_id=matiere_id).first()
        if affectation:
            affectation.professeur_id = professeur_id
            affectation.coefficient = coefficient
            affectation.active = True
        else:
            db.session.add(Affectation(
                professeur_id=professeur_id, classe_id=classe_id,
                matiere_id=matiere_id, coefficient=coefficient,
            ))
        db.session.commit()
        flash("Affectation enregistrée.", "success")
        return redirect(url_for("admin.affectations"))
    return render_template(
        "admin/affectations.html",
        affectations=Affectation.query.join(Classe).filter(Classe.annee_scolaire_id == annee_active_id()).all(),
        classes=classes_ordonnees(),
        matieres=matieres_annee_active(),
        professeurs=professeurs_annee_active(),
    )


@bp.route("/affectations/<int:affectation_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_affectation(affectation_id):
    affectation = Affectation.query.get_or_404(affectation_id)
    ancien_coef = affectation.coefficient
    affectation.coefficient = float(request.form["coefficient"])
    if ancien_coef != affectation.coefficient:
        db.session.add(AuditLog(
            table_cible="affectation", enregistrement_id=affectation.id, champ="coefficient",
            ancienne_valeur=str(ancien_coef), nouvelle_valeur=str(affectation.coefficient),
            auteur_id=session.get("user_id"),
        ))
    db.session.commit()
    flash(
        f"Coefficient de {affectation.matiere.nom} pour {affectation.classe.nom} mis à jour.",
        "success",
    )
    return redirect(url_for("admin.affectations"))


# --------------------------------- Élèves -----------------------------------
@bp.route("/eleves", methods=["GET", "POST"])
@role_required("admin")
def eleves():
    if request.method == "POST":
        eleve = Eleve(
            matricule=request.form["matricule"].strip(),
            nom=request.form["nom"].strip(),
            prenoms=request.form["prenoms"].strip(),
            sexe=request.form["sexe"],
            date_naissance=request.form["date_naissance"],
            lieu_naissance=request.form["lieu_naissance"],
            classe_id=int(request.form["classe_id"]),
        )
        db.session.add(eleve)
        db.session.flush()

        nom_parent = request.form.get("parent_nom_prenom", "").strip()
        telephone_parent = request.form.get("parent_telephone", "").strip()
        if nom_parent and telephone_parent:
            db.session.add(ContactParent(
                eleve_id=eleve.id,
                nom_prenom=nom_parent,
                fonction=request.form.get("parent_fonction", "Autre"),
                telephone=telephone_parent,
            ))

        montant_versement = request.form.get("paiement_montant", "").strip()
        if montant_versement:
            db.session.add(Paiement(
                eleve_id=eleve.id,
                montant=float(montant_versement),
                date=request.form.get("paiement_date", "").strip() or datetime.now().strftime("%d/%m/%Y"),
                numero_recu=generer_numero_recu(),
                enregistre_par_id=session.get("user_id"),
            ))

        db.session.commit()
        flash("Élève créé.", "success")
        return redirect(url_for("admin.eleves"))

    # Filtre par classe + pagination : indispensable au-delà de quelques
    # centaines d'élèves (afficher 5000 lignes d'un coup dans un tableau
    # HTML serait très lent à charger, surtout sur mobile).
    classe_id = request.args.get("classe_id", type=int)
    page = request.args.get("page", 1, type=int)
    recherche = request.args.get("q", "").strip()

    requete = eleves_annee_active()
    if classe_id:
        requete = requete.filter_by(classe_id=classe_id)
    if recherche:
        motif = f"%{recherche}%"
        requete = requete.filter(
            db.or_(Eleve.nom.ilike(motif), Eleve.prenoms.ilike(motif), Eleve.matricule.ilike(motif))
        )
    requete = requete.order_by(Eleve.nom, Eleve.prenoms)

    pagination = requete.paginate(page=page, per_page=100, error_out=False)

    return render_template(
        "admin/eleves.html", eleves=pagination.items, pagination=pagination,
        classes=classes_ordonnees(), classe_id=classe_id, recherche=recherche,
        trimestres=trimestres_annee_active(),
    )


@bp.route("/eleves/<int:eleve_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_eleve(eleve_id):
    eleve = Eleve.query.get_or_404(eleve_id)
    if not appartient_a_annee_active(eleve):
        abort(404)

    if Note.query.filter_by(eleve_id=eleve.id).first():
        flash(
            f"Impossible de supprimer {eleve.nom_complet()} : des notes existent déjà pour cet élève. "
            "Archive d'abord l'année scolaire si tu veux garder une trace, avant de le retirer.",
            "danger",
        )
        return redirect(url_for("admin.eleves"))

    ContactParent.query.filter_by(eleve_id=eleve.id).delete()
    Assiduite.query.filter_by(eleve_id=eleve.id).delete()
    db.session.delete(eleve)
    db.session.commit()
    flash(f"{eleve.nom_complet()} a été retiré de la liste.", "success")
    return redirect(url_for("admin.eleves"))


# ------------------------------ Calendrier -----------------------------------
@bp.route("/calendrier", methods=["GET", "POST"])
@role_required("admin")
def calendrier():
    if request.method == "POST":
        db.session.add(Trimestre(
            numero=int(request.form["numero"]),
            annee_scolaire=request.form["annee_scolaire"],
            date_debut=request.form["date_debut"],
            date_fin=request.form["date_fin"],
        ))
        db.session.commit()
        flash("Trimestre enregistré.", "success")
        return redirect(url_for("admin.calendrier"))
    return render_template(
        "admin/calendrier.html",
        trimestres=trimestres_annee_active(),
    )


@bp.route("/calendrier/<int:trimestre_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_trimestre(trimestre_id):
    trimestre = Trimestre.query.get_or_404(trimestre_id)
    if Note.query.filter_by(trimestre_id=trimestre.id).first():
        flash(
            "Impossible de supprimer ce trimestre : des notes y sont déjà rattachées. "
            "Modifie plutôt ses dates.",
            "danger",
        )
        return redirect(url_for("admin.calendrier"))
    db.session.delete(trimestre)
    db.session.commit()
    flash("Trimestre supprimé.", "success")
    return redirect(url_for("admin.calendrier"))


# -------------------------------- Audit log -----------------------------------
@bp.route("/audit")
@role_required("admin")
def audit():
    logs = AuditLog.query.order_by(AuditLog.date.desc()).limit(200).all()
    return render_template("admin/audit.html", logs=logs)


# -------------------------------- Sécurité des connexions -----------------------------------
@bp.route("/securite")
@role_required("admin")
def securite():
    comptes = Utilisateur.query.order_by(Utilisateur.identifiant).all()
    journal = JournalConnexion.query.order_by(JournalConnexion.date.desc()).limit(200).all()
    return render_template("admin/securite.html", comptes=comptes, journal=journal)


@bp.route("/securite/<int:utilisateur_id>/deverrouiller", methods=["POST"])
@role_required("admin")
def deverrouiller_compte(utilisateur_id):
    utilisateur = Utilisateur.query.get_or_404(utilisateur_id)
    deverrouiller_manuellement(utilisateur, ip=request.remote_addr)
    flash(f"Compte « {utilisateur.identifiant} » débloqué.", "success")
    return redirect(url_for("admin.securite"))


# ----------------------------- Établissement / logo -----------------------------
@bp.route("/mon-compte", methods=["GET", "POST"])
@role_required("admin")
def mon_compte():
    utilisateur = Utilisateur.query.get_or_404(session["user_id"])

    if request.method == "POST":
        nouvel_identifiant = request.form.get("identifiant", "").strip()
        nouveau_mot_de_passe = request.form.get("mot_de_passe", "").strip()
        mot_de_passe_actuel = request.form.get("mot_de_passe_actuel", "")

        # Un changement d'identifiant ou de mot de passe exige de
        # reconfirmer le mot de passe ACTUEL : sans ce contrôle, une
        # session laissée ouverte (poste partagé de la salle des profs,
        # session volée) suffirait à un tiers pour prendre durablement
        # le contrôle du compte admin, en changeant ses identifiants sans
        # jamais avoir connu le mot de passe d'origine.
        if nouvel_identifiant or nouveau_mot_de_passe:
            if not utilisateur.check_password(mot_de_passe_actuel):
                flash("Mot de passe actuel incorrect : aucune modification n'a été appliquée.", "danger")
                return redirect(url_for("admin.mon_compte"))

        if nouvel_identifiant and nouvel_identifiant != utilisateur.identifiant:
            if Utilisateur.query.filter(Utilisateur.identifiant == nouvel_identifiant,
                                         Utilisateur.id != utilisateur.id).first():
                flash(f"L'identifiant « {nouvel_identifiant} » est déjà utilisé.", "danger")
                return redirect(url_for("admin.mon_compte"))
            utilisateur.identifiant = nouvel_identifiant

        if nouveau_mot_de_passe:
            try:
                utilisateur.set_password(nouveau_mot_de_passe)
            except ValueError as erreur:
                flash(str(erreur), "danger")
                return redirect(url_for("admin.mon_compte"))

        db.session.commit()
        flash("Tes identifiants ont été mis à jour.", "success")
        return redirect(url_for("admin.mon_compte"))

    return render_template("admin/mon_compte.html", utilisateur=utilisateur)


@bp.route("/etablissement", methods=["GET", "POST"])
@role_required("admin")
def etablissement():
    etab = Etablissement.query.first()
    if not etab:
        etab = Etablissement(nom="")
        db.session.add(etab)
        db.session.flush()

    if request.method == "POST":
        etab.nom = request.form["nom"].strip()
        etab.code_creation = request.form.get("code_creation", "").strip()
        etab.statut = request.form.get("statut", "").strip()
        etab.drena = request.form.get("drena", "").strip()
        etab.annee_scolaire = request.form.get("annee_scolaire", "").strip()
        etab.email = request.form.get("email", "").strip()
        etab.nom_directeur = request.form.get("nom_directeur", "").strip()
        etab.nom_censeur = request.form.get("nom_censeur", "").strip()
        etab.nom_educateur = request.form.get("nom_educateur", "").strip()
        etab.nom_chef_etablissement = request.form.get("nom_chef_etablissement", "").strip()

        fichier = request.files.get("logo")
        if fichier and fichier.filename:
            chemin = _enregistrer_image(fichier, "logo")
            if chemin:
                etab.logo_path = url_for("static", filename=chemin)
            else:
                flash("Format d'image non supporté pour le logo.", "warning")

        db.session.commit()
        flash("Informations de l'établissement mises à jour.", "success")
        return redirect(url_for("admin.etablissement"))

    return render_template("admin/etablissement.html", etablissement=etab)


# --------------------------------- Photo élève ------------------------------------
@bp.route("/eleves/<int:eleve_id>/photo", methods=["POST"])
@role_required("admin")
def photo_eleve(eleve_id):
    eleve = Eleve.query.get_or_404(eleve_id)
    if not appartient_a_annee_active(eleve):
        abort(404)
    fichier = request.files.get("photo")
    if fichier and fichier.filename:
        chemin = _enregistrer_image(fichier, f"eleve{eleve_id}")
        if chemin:
            eleve.photo_path = url_for("static", filename=chemin)
            db.session.commit()
            flash("Photo enregistrée.", "success")
        else:
            flash("Format d'image non supporté pour la photo.", "warning")
    return redirect(url_for("admin.eleves"))


# ------------------------------- Moyennes par matière -------------------------------
@bp.route("/moyennes-matieres")
@role_required("admin")
def moyennes_matieres():
    classe_id = request.args.get("classe_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()

    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[-1] if trimestres else None)

    lignes = []
    if classe_choisie and trimestre_choisi:
        lignes = moyennes_par_matiere(classe_choisie.id, trimestre_choisi.id)

    return render_template(
        "admin/moyennes_matieres.html",
        classes=classes, trimestres=trimestres,
        classe_choisie=classe_choisie, trimestre_choisi=trimestre_choisi, lignes=lignes,
    )


# ---------------------------------- Statistiques ----------------------------------
@bp.route("/statistiques")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def statistiques():
    trimestre_id = request.args.get("trimestre_id", type=int)
    trimestres = trimestres_annee_active()
    trimestre_choisi = (
        Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[-1] if trimestres else None)
    )

    lignes = []
    ecole = None
    ecole_annuelle = None
    if trimestre_choisi:
        for classe in classes_ordonnees():
            classement = classement_dense_rank(classe.id, trimestre_choisi.id)
            resultats = resultats_classe(classe.id, trimestre_choisi.id)
            par_sexe = taux_reussite_par_sexe(classe.id, trimestre_choisi.id)
            effectif = len(classement)
            admis = sum(1 for l in classement if l["moyenne"] >= 10)
            lignes.append({
                "classe": classe,
                "effectif": effectif,
                "moyenne_generale": resultats["moyenne_generale"],
                "moyenne_min": resultats["moyenne_min"],
                "moyenne_max": resultats["moyenne_max"],
                "taux_reussite": round((admis / effectif) * 100, 1) if effectif else 0,
                "admis": admis,
                "par_sexe": par_sexe,
            })

        ecole = taux_reussite_ecole(trimestre_choisi.id)
        if trimestre_choisi.numero == 3:
            ecole_annuelle = taux_reussite_annuel_ecole(trimestre_choisi.annee_scolaire)

    return render_template(
        "admin/statistiques.html",
        trimestres=trimestres, trimestre_choisi=trimestre_choisi, lignes=lignes,
        ecole=ecole, ecole_annuelle=ecole_annuelle,
    )


@bp.route("/matieres/<int:matiere_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_matiere(matiere_id):
    matiere = Matiere.query.get_or_404(matiere_id)
    if not appartient_a_annee_active(matiere):
        abort(404)
    ancien_coef = matiere.coefficient
    matiere.nom = request.form["nom"].strip()
    matiere.coefficient = float(request.form["coefficient"])
    matiere.groupe = request.form["groupe"]
    if ancien_coef != matiere.coefficient:
        db.session.add(AuditLog(
            table_cible="matiere", enregistrement_id=matiere.id, champ="coefficient",
            ancienne_valeur=str(ancien_coef), nouvelle_valeur=str(matiere.coefficient),
            auteur_id=session.get("user_id"),
        ))
    db.session.commit()
    flash(f"Matière « {matiere.nom} » mise à jour.", "success")
    return redirect(url_for("admin.matieres"))


@bp.route("/matieres/<int:matiere_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_matiere(matiere_id):
    matiere = Matiere.query.get_or_404(matiere_id)
    if not appartient_a_annee_active(matiere):
        abort(404)
    affectations_liees = Affectation.query.filter_by(matiere_id=matiere.id).first()
    if affectations_liees:
        flash(
            f"Impossible de supprimer « {matiere.nom} » : elle est déjà affectée à une classe. "
            "Retire d'abord ses affectations (page Affectations).",
            "danger",
        )
        return redirect(url_for("admin.matieres"))
    db.session.delete(matiere)
    db.session.commit()
    flash("Matière supprimée.", "success")
    return redirect(url_for("admin.matieres"))


# ------------------------- Matières par classe (programme + coefficients) -------------------------
@bp.route("/matieres-par-classe", methods=["GET", "POST"])
@role_required("admin")
def matieres_par_classe():
    """
    Configuration du programme d'une classe : quelles matières y sont
    enseignées et avec quel coefficient — indépendamment de toute autre
    classe. C'est cette configuration (table Affectation, active=True)
    qui détermine, et SEULE, ce qui apparaît dans la saisie des notes,
    les moyennes, les classements et les bulletins de la classe — jamais
    la simple existence d'une matière dans la liste générale de l'année.
    """
    classe_id = request.args.get("classe_id", type=int) or request.form.get("classe_id", type=int)
    classe_choisie = Classe.query.get(classe_id) if classe_id else None
    if classe_choisie and not appartient_a_annee_active(classe_choisie):
        abort(404)

    if request.method == "POST":
        if not classe_choisie:
            abort(400)
        matieres = matieres_annee_active()
        for m in matieres:
            actif = request.form.get(f"actif_{m.id}") == "1"
            coef_brut = request.form.get(f"coef_{m.id}", "").strip()
            ordre_brut = request.form.get(f"ordre_{m.id}", "").strip()
            affectation = Affectation.query.filter_by(classe_id=classe_choisie.id, matiere_id=m.id).first()

            if not actif:
                # On ne supprime jamais la ligne : le professeur éventuellement
                # déjà assigné et les notes déjà saisies restent en base,
                # seule l'apparition dans les calculs/bulletins est coupée.
                if affectation and affectation.active:
                    affectation.active = False
                continue

            try:
                coefficient = float(coef_brut) if coef_brut else m.coefficient
            except ValueError:
                coefficient = m.coefficient
            ordre = int(ordre_brut) if ordre_brut.isdigit() else 0

            if affectation:
                affectation.active = True
                affectation.coefficient = coefficient
                affectation.ordre_affichage = ordre
            else:
                db.session.add(Affectation(
                    classe_id=classe_choisie.id, matiere_id=m.id, professeur_id=None,
                    coefficient=coefficient, ordre_affichage=ordre, active=True,
                ))
        db.session.commit()
        flash(f"Programme de {classe_choisie.nom} enregistré.", "success")
        return redirect(url_for("admin.matieres_par_classe", classe_id=classe_choisie.id))

    lignes = []
    if classe_choisie:
        matieres = matieres_annee_active()
        affectations_par_matiere = {
            a.matiere_id: a for a in Affectation.query.filter_by(classe_id=classe_choisie.id).all()
        }
        for i, m in enumerate(matieres):
            aff = affectations_par_matiere.get(m.id)
            lignes.append({
                "matiere": m,
                "actif": bool(aff and aff.active),
                "coefficient": aff.coefficient if aff else m.coefficient,
                "ordre": aff.ordre_affichage if aff else i,
                "professeur": aff.professeur if aff else None,
            })
        lignes.sort(key=lambda l: (l["ordre"], l["matiere"].nom))

    niveaux = niveaux_ordonnes()
    classes_par_niveau = {n.id: [] for n in niveaux}
    for c in classes_ordonnees():
        classes_par_niveau.setdefault(c.niveau_id, []).append(c)

    return render_template(
        "admin/matieres_par_classe.html",
        niveaux=niveaux, classes_par_niveau=classes_par_niveau,
        classe_choisie=classe_choisie, lignes=lignes,
    )


# ------------------------------ Listes par classe (imprimables) ------------------------------
@bp.route("/listes")
@role_required("admin")
def listes():
    return render_template("admin/listes.html", classes=classes_ordonnees())


@bp.route("/listes/<int:classe_id>")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def liste_classe(classe_id):
    classe = Classe.query.get_or_404(classe_id)
    etab = Etablissement.query.first()
    eleves_tries = sorted(classe.eleves, key=lambda e: (e.nom, e.prenoms))
    return render_template("admin/liste_classe.html", classe=classe, eleves=eleves_tries, etablissement=etab)


# --------------------------------- Contact Parents -------------------------------
@bp.route("/contacts", methods=["GET", "POST"])
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def contacts():
    classe_id = request.args.get("classe_id", type=int)
    classes = classes_ordonnees()
    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)

    if request.method == "POST":
        if session.get("role") != "admin":
            abort(403)
        db.session.add(ContactParent(
            eleve_id=int(request.form["eleve_id"]),
            nom_prenom=request.form["nom_prenom"].strip(),
            fonction=request.form["fonction"],
            telephone=request.form["telephone"].strip(),
        ))
        db.session.commit()
        flash("Contact enregistré.", "success")
        return redirect(url_for("admin.contacts", classe_id=classe_id))

    eleves = []
    if classe_choisie:
        eleves = sorted(classe_choisie.eleves, key=lambda e: (e.nom, e.prenoms))

    return render_template(
        "admin/contacts.html",
        classes=classes, classe_choisie=classe_choisie, eleves=eleves,
    )


@bp.route("/contacts/<int:contact_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_contact(contact_id):
    contact = ContactParent.query.get_or_404(contact_id)
    contact.nom_prenom = request.form["nom_prenom"].strip()
    contact.fonction = request.form["fonction"]
    contact.telephone = request.form["telephone"].strip()
    db.session.commit()
    flash("Contact mis à jour.", "success")
    return redirect(url_for("admin.contacts", classe_id=contact.eleve.classe_id))


@bp.route("/contacts/<int:contact_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_contact(contact_id):
    contact = ContactParent.query.get_or_404(contact_id)
    classe_id = contact.eleve.classe_id
    db.session.delete(contact)
    db.session.commit()
    flash("Contact supprimé.", "success")
    return redirect(url_for("admin.contacts", classe_id=classe_id))


@bp.route("/contacts/imprimer/<int:classe_id>")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def contacts_imprimer(classe_id):
    classe = Classe.query.get_or_404(classe_id)
    etablissement = Etablissement.query.first()
    eleves = sorted(classe.eleves, key=lambda e: (e.nom, e.prenoms))
    return render_template(
        "admin/contacts_imprimer.html", classe=classe, eleves=eleves, etablissement=etablissement,
    )


def _ligne_assiduite_conduite(eleve, trimestre):
    absences = heures_absence(eleve.id, trimestre.date_debut, trimestre.date_fin)
    conduite = note_conduite_auto(absences["total"], absences["justifiees"])
    return {
        "eleve": eleve,
        "heures_absence": absences["total"],
        "heures_justifiees": absences["justifiees"],
        "heures_non_justifiees": absences["non_justifiees"],
        "conduite": conduite,
    }


@bp.route("/listes/conduite")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def conduite():
    """
    Liste par classe et par trimestre : infos élève, heures d'absence
    (total / justifiées / non justifiées) et conduite calculée
    automatiquement — conduite = 16 - ((heures absence - heures justifiées) / 3).
    """
    classe_id = request.args.get("classe_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()

    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    lignes = []
    if classe_choisie and trimestre_choisi:
        eleves_tries = sorted(classe_choisie.eleves, key=lambda e: (e.nom, e.prenoms))
        lignes = [_ligne_assiduite_conduite(e, trimestre_choisi) for e in eleves_tries]

    return render_template(
        "admin/conduite.html",
        classes=classes, trimestres=trimestres,
        classe_choisie=classe_choisie, trimestre_choisi=trimestre_choisi, lignes=lignes,
    )


@bp.route("/listes/conduite/imprimer/<int:classe_id>/<int:trimestre_id>")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def conduite_imprimer(classe_id, trimestre_id):
    classe = Classe.query.get_or_404(classe_id)
    trimestre = Trimestre.query.get_or_404(trimestre_id)
    etablissement = Etablissement.query.first()

    eleves_tries = sorted(classe.eleves, key=lambda e: (e.nom, e.prenoms))
    lignes = [_ligne_assiduite_conduite(e, trimestre) for e in eleves_tries]

    return render_template(
        "admin/conduite_imprimer.html",
        classe=classe, trimestre=trimestre, lignes=lignes, etablissement=etablissement,
    )


# --------------------------- Vérification des moyennes ---------------------------
@bp.route("/verification-moyennes")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def verification_moyennes():
    classe_id = request.args.get("classe_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()

    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    return render_template(
        "admin/verification_moyennes.html",
        classes=classes, trimestres=trimestres,
        classe_choisie=classe_choisie, trimestre_choisi=trimestre_choisi,
    )


@bp.route("/verification-moyennes/imprimer/<int:classe_id>/<int:trimestre_id>")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def verification_moyennes_imprimer(classe_id, trimestre_id):
    classe = Classe.query.get_or_404(classe_id)
    trimestre = Trimestre.query.get_or_404(trimestre_id)
    etablissement = Etablissement.query.first()
    fiche = fiche_verification_moyennes(classe_id, trimestre_id)

    return render_template(
        "admin/verification_moyennes_imprimer.html",
        classe=classe, trimestre=trimestre, etablissement=etablissement,
        matieres=fiche["matieres"], eleves=fiche["eleves"],
    )


@bp.route("/verification-moyennes/annuelle/imprimer/<int:classe_id>/<annee_scolaire>")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def verification_moyenne_annuelle_imprimer(classe_id, annee_scolaire):
    classe = Classe.query.get_or_404(classe_id)
    etablissement = Etablissement.query.first()
    fiche = fiche_verification_moyenne_annuelle(classe_id, annee_scolaire)

    return render_template(
        "admin/verification_moyenne_annuelle_imprimer.html",
        classe=classe, annee_scolaire=annee_scolaire, etablissement=etablissement,
        eleves=fiche["eleves"],
    )


# ------------------------------------ Bulletins ------------------------------------
@bp.route("/bulletins")
@role_required_any("admin", "directeur", "censeur", "chef_etablissement")
def bulletins():
    classe_id = request.args.get("classe_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()

    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    eleves = []
    autorisations = {}
    if classe_choisie:
        eleves = sorted(classe_choisie.eleves, key=lambda e: (e.nom, e.prenoms))
        if trimestre_choisi:
            for e in eleves:
                autorisations[e.id] = verifier_droit_bulletin(e.id, trimestre_choisi.numero)["autorise"]

    return render_template(
        "admin/bulletins.html",
        classes=classes, trimestres=trimestres,
        classe_choisie=classe_choisie, trimestre_choisi=trimestre_choisi, eleves=eleves,
        autorisations=autorisations,
    )


# ------------------------------- Sauvegarde locale --------------------------------
@bp.route("/sauvegarde", methods=["GET", "POST"])
@role_required("admin")
def sauvegarde():
    """
    Exporte la base de données dans un fichier horodaté, enregistré
    directement dans le dossier `sauvegardes/` du projet (plus besoin de
    clé USB). Deux modes selon la base utilisée (détecté automatiquement
    via DATABASE_URL) :
    - PostgreSQL : export SQL via `pg_dump` (nécessite les outils
      clients PostgreSQL installés sur le serveur) ;
    - SQLite (ex. déploiement simplifié type PythonAnywhere) : simple
      copie du fichier .db, qui contient déjà toute la base.
    """
    dossier_sauvegardes = current_app.config["EXPORT_DIR"]
    infos = urlparse(current_app.config["DATABASE_URL"])
    est_sqlite = infos.scheme.startswith("sqlite")

    if request.method == "POST":
        horodatage = datetime.now().strftime("%Y-%m-%d_%Hh%Mmin%S")

        if est_sqlite:
            # Pour une URL du type sqlite:///chemin/vers/base.db (relatif
            # à la racine du projet) ou sqlite:////chemin/absolu/base.db.
            chemin_source = current_app.config["DATABASE_URL"].split("sqlite:///", 1)[-1]
            chemin_source = Path(chemin_source)
            if not chemin_source.is_absolute():
                chemin_source = Path(current_app.root_path).parent / chemin_source
            nom_fichier = f"sauvegarde_gestion_scolaire_{horodatage}.db"
            chemin_fichier = dossier_sauvegardes / nom_fichier
            try:
                shutil.copy2(chemin_source, chemin_fichier)
            except OSError as erreur:
                flash(f"Échec de la sauvegarde : {erreur}", "danger")
                return redirect(url_for("admin.sauvegarde"))
            flash(f"Sauvegarde enregistrée : {nom_fichier}", "success")
            return redirect(url_for("admin.sauvegarde"))

        nom_fichier = f"sauvegarde_gestion_scolaire_{horodatage}.sql"
        chemin_fichier = dossier_sauvegardes / nom_fichier

        env_pg = os.environ.copy()
        if infos.password:
            env_pg["PGPASSWORD"] = infos.password

        commande = [
            "pg_dump",
            "--host", infos.hostname or "localhost",
            "--port", str(infos.port or 5432),
            "--username", infos.username or "postgres",
            "--format", "plain",
            "--file", str(chemin_fichier),
            (infos.path or "/gestion_scolaire").lstrip("/"),
        ]

        try:
            resultat = subprocess.run(commande, env=env_pg, capture_output=True, text=True, timeout=120)
        except FileNotFoundError:
            flash(
                "pg_dump est introuvable sur ce serveur. Installe les outils clients PostgreSQL "
                "(postgresql-client) pour activer la sauvegarde.",
                "danger",
            )
            return redirect(url_for("admin.sauvegarde"))

        if resultat.returncode != 0:
            flash(f"Échec de la sauvegarde : {resultat.stderr.strip()[:300]}", "danger")
            if chemin_fichier.exists():
                chemin_fichier.unlink()
            return redirect(url_for("admin.sauvegarde"))

        flash(f"Sauvegarde enregistrée : {nom_fichier}", "success")
        return redirect(url_for("admin.sauvegarde"))

    motif = "sauvegarde_*.db" if est_sqlite else "sauvegarde_*.sql"
    fichiers = sorted(dossier_sauvegardes.glob(motif), reverse=True)
    sauvegardes = [
        {
            "nom": f.name,
            "date": datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M"),
            "taille_ko": round(f.stat().st_size / 1024, 1),
        }
        for f in fichiers
    ]
    return render_template(
        "admin/sauvegarde.html",
        sauvegardes=sauvegardes, dossier=str(dossier_sauvegardes),
    )


# ---------------------------- Années scolaires -------------------------------
@bp.route("/annees-scolaires")
@role_required("admin")
def annees_scolaires():
    return render_template(
        "admin/annees_scolaires.html",
        annee=annee_active(), archivees=annees_archivees(), fin_annee_proche=verifier_fin_annee(),
    )


@bp.route("/annees-scolaires/nouvelle", methods=["POST"])
@role_required("admin")
def nouvelle_annee():
    """
    Bascule vers une nouvelle année scolaire (cahier des charges, section
    4) : archive l'année active telle quelle (rien n'est supprimé ni
    modifié) et démarre une nouvelle année vide, à peupler. Action
    volontairement manuelle : jamais déclenchée automatiquement, pour ne
    jamais couper l'accès à l'année en cours sans validation humaine.
    """
    libelle = request.form.get("libelle", "").strip()
    if not libelle:
        flash("Indique le libellé de la nouvelle année (ex: 2026-2027).", "danger")
        return redirect(url_for("admin.annees_scolaires"))

    if AnneeScolaire.query.filter_by(libelle=libelle).first():
        flash(f"Une année scolaire « {libelle} » existe déjà.", "danger")
        return redirect(url_for("admin.annees_scolaires"))

    ancienne = annee_active()
    date_debut = request.form.get("date_debut", "").strip() or None
    date_fin = request.form.get("date_fin", "").strip() or None
    nouvelle = nouvelle_annee_scolaire(libelle, date_debut=date_debut, date_fin=date_fin)

    if request.form.get("copier_profs_matieres") and ancienne:
        copier_professeurs_et_matieres(ancienne.id, nouvelle.id)
        flash(
            f"Nouvelle année {libelle} démarrée : liste des professeurs et matières reprise "
            f"de {ancienne.libelle} (à vérifier/ajuster). Élèves, classes, affectations, notes, "
            "absences et paiements sont à ressaisir pour cette nouvelle année.",
            "success",
        )
    else:
        flash(
            f"Nouvelle année {libelle} démarrée, données opérationnelles remises à zéro. "
            f"L'année {ancienne.libelle if ancienne else 'précédente'} reste consultable dans les Archives.",
            "success",
        )
    return redirect(url_for("admin.annees_scolaires"))
