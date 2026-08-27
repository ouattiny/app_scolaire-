"""
Module Scolarité — gestion des frais de scolarité par classe, de leur
échéancier flexible (nombre de tranches libre) et des paiements des
élèves. Réservé à l'administrateur pour la saisie ; le portail Direction
peut consulter.
"""
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from sqlalchemy.orm import joinedload
from .models import db, Classe, Eleve, Trimestre, Etablissement, FraisScolarite, EcheancierTranche, Paiement, AuditLog
from .auth import role_required, role_required_any
from .utils import classes_ordonnees
from .annee import annee_active_id
from .scolarite import (
    total_paye, verifier_droit_bulletin, statut_tranches, trimestres_autorises,
    generer_numero_recu, statistiques_scolarite,
)

bp = Blueprint("scolarite", __name__, url_prefix="/admin/scolarite")

ROLES_CONSULTATION = ("admin", "directeur", "censeur", "chef_etablissement", "secretaire")


def _montant_positif(valeur_brute, nom_champ="montant"):
    """
    Convertit et valide un montant d'argent envoyé par un formulaire :
    doit être un nombre strictement positif. Sans ce contrôle, rien
    n'empêchait d'enregistrer un montant de scolarité, une tranche ou un
    paiement à 0, voire négatif (erreur de saisie, ou script qui
    trafiquerait le formulaire) — ce qui fausserait silencieusement la
    comptabilité et le calcul du solde restant dû d'un élève. Lève
    ValueError avec un message affichable tel quel dans un flash().
    """
    try:
        valeur = float(valeur_brute)
    except (TypeError, ValueError):
        raise ValueError(f"Le champ « {nom_champ} » doit être un nombre.")
    if valeur <= 0:
        raise ValueError(f"Le champ « {nom_champ} » doit être un montant strictement positif.")
    return valeur


def _annee_courante():
    etab = Etablissement.query.first()
    return etab.annee_scolaire if etab and etab.annee_scolaire else ""


# ------------------------------- Frais de scolarité par classe -------------------------------
@bp.route("/verifier-recu")
@role_required_any(*ROLES_CONSULTATION)
def verifier_recu():
    """
    Recherche un paiement par son numéro de reçu, pour vérifier qu'un
    reçu présenté par un élève ou un parent est authentique (le numéro
    n'étant jamais modifiable, une correspondance exacte garantit que le
    reçu correspond bien à un paiement réellement enregistré).
    """
    numero_saisi = request.args.get("numero", "").strip()
    paiement = None
    recherche_effectuee = bool(numero_saisi)
    if numero_saisi:
        paiement = Paiement.query.filter_by(numero_recu=numero_saisi.upper()).first()

    return render_template(
        "admin/scolarite_verifier_recu.html",
        numero_saisi=numero_saisi, paiement=paiement, recherche_effectuee=recherche_effectuee,
    )


@bp.route("/")
@role_required_any(*ROLES_CONSULTATION)
def accueil():
    classes = classes_ordonnees()
    annee = _annee_courante()
    frais_par_classe = {
        f.classe_id: f for f in FraisScolarite.query.filter_by(annee_scolaire=annee).all()
    } if annee else {}
    return render_template(
        "admin/scolarite_accueil.html", classes=classes, annee=annee, frais_par_classe=frais_par_classe,
    )


@bp.route("/frais/creer", methods=["POST"])
@role_required("admin")
def creer_frais():
    # Comme pour /admin/affectations : classe_id arrive du formulaire en
    # chaîne de caractères (value des <option>), alors que
    # FraisScolarite.classe_id est un Integer côté modèle et PostgreSQL —
    # conversion explicite avant toute requête pour éviter la même erreur
    # "operator does not exist: integer = character varying".
    classe_id = int(request.form["classe_id"])
    annee = request.form.get("annee_scolaire", "").strip() or _annee_courante()
    try:
        montant_total = _montant_positif(request.form["montant_total"], "montant total")
    except ValueError as erreur:
        flash(str(erreur), "danger")
        return redirect(url_for("scolarite.accueil"))

    existant = FraisScolarite.query.filter_by(classe_id=classe_id, annee_scolaire=annee).first()
    if existant:
        flash("Un montant de scolarité existe déjà pour cette classe et cette année — modifie-le plutôt.", "warning")
        return redirect(url_for("scolarite.tranches", frais_id=existant.id))

    frais = FraisScolarite(classe_id=classe_id, annee_scolaire=annee, montant_total=montant_total)
    db.session.add(frais)
    db.session.commit()
    flash("Montant de scolarité créé. Configure maintenant son échéancier.", "success")
    return redirect(url_for("scolarite.tranches", frais_id=frais.id))


# ------------------------------- Échéancier (tranches flexibles) -------------------------------
@bp.route("/frais/<int:frais_id>/tranches", methods=["GET", "POST"])
@role_required_any(*ROLES_CONSULTATION)
def tranches(frais_id):
    frais = FraisScolarite.query.get_or_404(frais_id)

    if request.method == "POST":
        if session.get("role") != "admin":
            flash("Seul l'administrateur peut modifier l'échéancier.", "danger")
            return redirect(url_for("scolarite.tranches", frais_id=frais_id))
        try:
            montant_exige = _montant_positif(request.form["montant_exige"], "montant exigé")
        except ValueError as erreur:
            flash(str(erreur), "danger")
            return redirect(url_for("scolarite.tranches", frais_id=frais_id))
        db.session.add(EcheancierTranche(
            frais_scolarite_id=frais.id,
            nom=request.form["nom"].strip(),
            montant_exige=montant_exige,
            trimestre_associe=int(request.form["trimestre_associe"]),
            date_limite=request.form.get("date_limite", "").strip(),
        ))
        db.session.commit()
        flash("Tranche ajoutée.", "success")
        return redirect(url_for("scolarite.tranches", frais_id=frais_id))

    total_tranches = sum(t.montant_exige for t in frais.tranches)
    return render_template(
        "admin/scolarite_tranches.html", frais=frais, total_tranches=round(total_tranches, 2),
    )


@bp.route("/tranches/<int:tranche_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_tranche(tranche_id):
    tranche = EcheancierTranche.query.get_or_404(tranche_id)
    frais_id = tranche.frais_scolarite_id
    db.session.delete(tranche)
    db.session.commit()
    flash("Tranche supprimée.", "success")
    return redirect(url_for("scolarite.tranches", frais_id=frais_id))


# ------------------------------------- Paiements -------------------------------------
@bp.route("/paiements", methods=["GET", "POST"])
@role_required_any(*ROLES_CONSULTATION)
def paiements():
    classe_id = request.args.get("classe_id", type=int)
    classes = classes_ordonnees()
    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)

    if request.method == "POST":
        if session.get("role") != "admin":
            flash("Seul l'administrateur peut enregistrer un paiement.", "danger")
            return redirect(url_for("scolarite.paiements", classe_id=classe_id))
        try:
            montant_paiement = _montant_positif(request.form["montant"], "montant")
        except ValueError as erreur:
            flash(str(erreur), "danger")
            return redirect(url_for("scolarite.paiements", classe_id=classe_id))
        db.session.add(Paiement(
            eleve_id=int(request.form["eleve_id"]),
            montant=montant_paiement,
            date=request.form["date"].strip(),
            numero_recu=generer_numero_recu(),
            enregistre_par_id=session.get("user_id"),
        ))
        db.session.commit()
        flash("Paiement enregistré.", "success")
        return redirect(url_for("scolarite.paiements", classe_id=classe_id))

    eleves = []
    if classe_choisie:
        eleves = sorted(classe_choisie.eleves, key=lambda e: (e.nom, e.prenoms))

    return render_template(
        "admin/scolarite_paiements.html",
        classes=classes, classe_choisie=classe_choisie, eleves=eleves, total_paye=total_paye,
    )


@bp.route("/paiements/<int:paiement_id>/modifier", methods=["POST"])
@role_required("admin")
def modifier_paiement(paiement_id):
    """
    Modifie un paiement déjà enregistré. Le numéro de reçu, lui, n'est
    jamais modifiable ici (voir modèle Paiement) : seule la date/le
    montant peuvent être corrigés, et chaque changement est tracé dans
    l'audit — indispensable pour la traçabilité des reçus (cahier des
    charges, section 7) : sans ça, un montant pourrait être changé après
    coup sans aucune trace de qui, quand, ni de la valeur d'origine.
    """
    paiement = Paiement.query.get_or_404(paiement_id)
    ancien_montant, ancienne_date = paiement.montant, paiement.date
    try:
        nouveau_montant = _montant_positif(request.form["montant"], "montant")
    except ValueError as erreur:
        flash(str(erreur), "danger")
        return redirect(url_for("scolarite.fiche_eleve", eleve_id=paiement.eleve_id))
    nouvelle_date = request.form["date"].strip()

    if nouveau_montant != ancien_montant:
        db.session.add(AuditLog(
            table_cible="paiement", enregistrement_id=paiement.id, champ="montant",
            ancienne_valeur=str(ancien_montant), nouvelle_valeur=str(nouveau_montant),
            auteur_id=session.get("user_id"),
        ))
    if nouvelle_date != ancienne_date:
        db.session.add(AuditLog(
            table_cible="paiement", enregistrement_id=paiement.id, champ="date",
            ancienne_valeur=ancienne_date, nouvelle_valeur=nouvelle_date,
            auteur_id=session.get("user_id"),
        ))

    paiement.montant = nouveau_montant
    paiement.date = nouvelle_date
    db.session.commit()
    flash("Paiement mis à jour.", "success")
    return redirect(url_for("scolarite.fiche_eleve", eleve_id=paiement.eleve_id))


@bp.route("/paiements/<int:paiement_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer_paiement(paiement_id):
    """
    Supprime un paiement (ex : saisie en double, erreur). Le numéro de
    reçu n'est jamais réutilisé (le compteur ne recule pas), et la
    suppression est tracée dans l'audit pour garder une trace de qui a
    supprimé quoi et quand — un reçu ne doit jamais pouvoir disparaître
    silencieusement des comptes de l'école.
    """
    paiement = Paiement.query.get_or_404(paiement_id)
    eleve_id = paiement.eleve_id
    db.session.add(AuditLog(
        table_cible="paiement", enregistrement_id=paiement.id, champ="suppression",
        ancienne_valeur=f"{paiement.numero_recu} — {paiement.montant} FCFA le {paiement.date}",
        nouvelle_valeur=None,
        auteur_id=session.get("user_id"),
    ))
    db.session.delete(paiement)
    db.session.commit()
    flash("Paiement supprimé.", "success")
    return redirect(url_for("scolarite.fiche_eleve", eleve_id=eleve_id))


@bp.route("/statistiques")
@role_required_any(*ROLES_CONSULTATION)
def statistiques():
    annee = _annee_courante()
    stats = statistiques_scolarite(annee)
    return render_template("admin/scolarite_statistiques.html", annee=annee, stats=stats)


@bp.route("/historique")
@role_required_any(*ROLES_CONSULTATION)
def historique():
    """
    Historique des versements de scolarité de L'ANNÉE ACTIVE (avec le
    montant total encaissé par jour) — utile pour le suivi de trésorerie.
    Pour l'historique d'une année archivée, voir le module Archives.

    Requête faite en une seule fois côté base de données (jointure +
    chargement anticipé de l'élève associé), plutôt que de charger tous
    les paiements en mémoire puis de faire une requête SQL par ligne
    pour retrouver l'élève (N+1) — indispensable pour rester rapide avec
    un très grand nombre de paiements.
    """
    classe_id = request.args.get("classe_id", type=int)
    classes = classes_ordonnees()
    classe_choisie = Classe.query.get(classe_id) if classe_id else None

    requete = (
        Paiement.query
        .join(Eleve, Paiement.eleve_id == Eleve.id)
        .filter(Eleve.annee_scolaire_id == annee_active_id())
        .options(joinedload(Paiement.eleve))
    )
    if classe_choisie:
        requete = requete.filter(Eleve.classe_id == classe_choisie.id)
    paiements_tous = requete.all()

    totaux_par_jour = {}
    for p in paiements_tous:
        totaux_par_jour.setdefault(p.date, 0.0)
        totaux_par_jour[p.date] += p.montant

    def _cle_tri_date(date_str):
        try:
            j, m, a = date_str.split("/")
            return (a, m, j)
        except (ValueError, AttributeError):
            return ("", "", "")

    jours = sorted(totaux_par_jour.keys(), key=_cle_tri_date, reverse=True)
    lignes_jours = [{"date": j, "total": round(totaux_par_jour[j], 2)} for j in jours]

    paiements_tries = sorted(paiements_tous, key=lambda p: _cle_tri_date(p.date), reverse=True)
    total_general = round(sum(p.montant for p in paiements_tous), 2)

    return render_template(
        "admin/scolarite_historique.html",
        classes=classes, classe_choisie=classe_choisie,
        lignes_jours=lignes_jours, paiements=paiements_tries, total_general=total_general,
    )


# ------------------------------------ Fiche élève ------------------------------------
@bp.route("/eleve/<int:eleve_id>")
@role_required_any(*ROLES_CONSULTATION)
def fiche_eleve(eleve_id):
    eleve = Eleve.query.get_or_404(eleve_id)
    annee = _annee_courante()
    frais = FraisScolarite.query.filter_by(classe_id=eleve.classe_id, annee_scolaire=annee).first()

    lignes_tranches = statut_tranches(eleve.id, frais)
    autorises = trimestres_autorises(eleve.id, annee)
    details_par_trimestre = {
        n: verifier_droit_bulletin(eleve.id, n, annee) for n in (1, 2, 3)
    }

    return render_template(
        "admin/fiche_eleve.html",
        eleve=eleve, frais=frais, lignes_tranches=lignes_tranches,
        total_paye=total_paye(eleve.id), autorises=autorises,
        details_par_trimestre=details_par_trimestre,
        paiements=sorted(eleve.paiements, key=lambda p: p.date),
    )
