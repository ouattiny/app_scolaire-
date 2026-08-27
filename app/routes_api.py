"""
API REST pour l'application mobile VIEW (professeurs, direction).
Toutes les routes de ce blueprint renvoient du JSON.

Authentification par jeton opaque (voir app/api_auth.py), jamais par
cookie de session : ce blueprint est donc exempté de la protection
CSRF dans app/__init__.py (CSRFProtect protège les formulaires qui
s'appuient sur un cookie de session envoyé automatiquement par le
navigateur ; un jeton porté dans l'en-tête Authorization n'est lui
jamais envoyé automatiquement par un navigateur tiers, donc la
falsification de requête inter-site ne s'applique pas ici).

Ce fichier ne couvre pour l'instant que le socle (connexion,
rafraîchissement, déconnexion, profil) — les endpoints métier (notes,
absences, pointage, bulletins) sont le chantier suivant, une fois cette
fondation validée.
"""
from datetime import datetime
from sqlalchemy.exc import IntegrityError
from flask import Blueprint, request, jsonify, g

from .models import db, Utilisateur, Affectation, Eleve, Trimestre, Note, AuditLog, EmploiDuTemps, Assiduite
from .utils import trimestres_annee_active
from .extensions import limiter
from .securite_connexion import (
    message_si_verrouille, enregistrer_tentative_echouee,
    enregistrer_tentative_identifiant_inconnu, enregistrer_connexion_reussie,
)
from .api_auth import emettre_paire_jetons, verifier_jeton, revoquer_groupe_session, jeton_requis, role_requis

bp = Blueprint("api", __name__, url_prefix="/api")

JOURS_SEMAINE = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]


def _erreur(message, code):
    return jsonify({"erreur": message}), code


def _profil_utilisateur(utilisateur):
    return {
        "id": utilisateur.id,
        "identifiant": utilisateur.identifiant,
        "role": utilisateur.role,
        "nom": utilisateur.nom_affiche(),
        "professeur_id": utilisateur.professeur_id,
    }


# ------------------------------- Authentification -------------------------------
@bp.route("/auth/login", methods=["POST"])
@limiter.limit("10 per minute")
def login():
    """
    Même politique de sécurité que la connexion web (routes_auth.py) :
    verrouillage progressif et journal de sécurité PARTAGÉS via
    securite_connexion.py — un même compte professeur qui échouerait sa
    connexion depuis son téléphone est soumis au même seuil de
    tentatives que depuis un ordinateur, et inversement. Message
    générique en cas d'échec, sans révéler si l'identifiant existe.
    """
    donnees = request.get_json(silent=True) or {}
    identifiant = (donnees.get("identifiant") or "").strip()
    mot_de_passe = donnees.get("mot_de_passe") or ""
    appareil = (donnees.get("appareil") or "").strip()[:150] or None
    ip = request.remote_addr

    if not identifiant or not mot_de_passe:
        return _erreur("Identifiant et mot de passe requis.", 400)

    utilisateur = Utilisateur.query.filter_by(identifiant=identifiant).first()

    if utilisateur and not utilisateur.actif:
        return _erreur("Ce compte a été désactivé. Contactez l'administration de l'établissement.", 403)

    message_verrou = message_si_verrouille(utilisateur)
    if message_verrou:
        return jsonify({
            "erreur": message_verrou,
            "secondes_restantes": utilisateur.secondes_avant_deblocage(),
        }), 423  # 423 Locked

    if utilisateur and utilisateur.check_password(mot_de_passe):
        enregistrer_connexion_reussie(utilisateur, ip=ip)
        acces, rafraichissement, expire_dans, _ = emettre_paire_jetons(
            utilisateur, appareil=appareil, ip=ip,
        )
        return jsonify({
            "jeton_acces": acces,
            "jeton_rafraichissement": rafraichissement,
            "expire_dans": expire_dans,
            "utilisateur": _profil_utilisateur(utilisateur),
        })

    if utilisateur:
        enregistrer_tentative_echouee(utilisateur, ip=ip)
        # Le compte vient peut-être de basculer en verrouillage à
        # l'instant : on l'annonce tout de suite plutôt que d'attendre
        # la tentative suivante (même comportement que la connexion web).
        message_verrou = message_si_verrouille(utilisateur)
        if message_verrou:
            return jsonify({
                "erreur": message_verrou,
                "secondes_restantes": utilisateur.secondes_avant_deblocage(),
            }), 423
    else:
        enregistrer_tentative_identifiant_inconnu(identifiant, ip=ip)

    return _erreur("Identifiants incorrects.", 401)


@bp.route("/auth/refresh", methods=["POST"])
@limiter.limit("30 per minute")
def refresh():
    """
    Échange un jeton de rafraîchissement valide contre une nouvelle
    paire de jetons. Rotation systématique : l'ancien jeton de
    rafraîchissement est révoqué immédiatement (jamais réutilisable),
    ce qui rend détectable le rejeu d'un jeton volé si le légitime
    l'utilise ensuite (deux tentatives sur un jeton déjà révoqué).
    """
    donnees = request.get_json(silent=True) or {}
    jeton_clair = donnees.get("jeton_rafraichissement") or ""

    jeton = verifier_jeton(jeton_clair, "rafraichissement")
    if not jeton:
        return _erreur("Jeton de rafraîchissement invalide ou expiré.", 401)

    utilisateur = db.session.get(Utilisateur, jeton.utilisateur_id)
    if not utilisateur:
        return _erreur("Jeton de rafraîchissement invalide ou expiré.", 401)

    revoquer_groupe_session(jeton.groupe_session)
    acces, rafraichissement, expire_dans, _ = emettre_paire_jetons(
        utilisateur, appareil=jeton.appareil, ip=request.remote_addr,
        groupe_session=jeton.groupe_session,
    )
    return jsonify({
        "jeton_acces": acces,
        "jeton_rafraichissement": rafraichissement,
        "expire_dans": expire_dans,
    })


@bp.route("/auth/logout", methods=["POST"])
@jeton_requis
def logout():
    """Révoque uniquement la connexion mobile courante (cet appareil) — les autres appareils connectés ne sont pas affectés."""
    revoquer_groupe_session(g.api_token.groupe_session)
    return jsonify({"message": "Déconnecté."})


# ------------------------------------ Profil -------------------------------------
@bp.route("/me", methods=["GET"])
@jeton_requis
def me():
    """
    Profil de l'utilisateur connecté. Pour un professeur, inclut ses
    affectations actives (classes/matières autorisées) : c'est cette
    liste, et uniquement elle, que l'application mobile doit utiliser
    pour construire ses écrans — jamais une copie mise en cache
    localement sans revérifier ici après une reconnexion.
    """
    utilisateur = g.api_utilisateur
    profil = _profil_utilisateur(utilisateur)

    if utilisateur.role == "professeur" and utilisateur.professeur_id:
        affectations = Affectation.query.filter_by(
            professeur_id=utilisateur.professeur_id, active=True,
        ).all()
        profil["affectations"] = [
            {
                "id": a.id,
                "classe_id": a.classe_id,
                "classe_nom": a.classe.nom,
                "matiere_id": a.matiere_id,
                "matiere_nom": a.matiere.nom,
                "coefficient": a.coefficient,
            }
            for a in affectations
        ]

    return jsonify(profil)


# =========================================================================
# Classes, matières, élèves — toujours filtrés par les affectations
# ACTIVES du professeur connecté. Aucune route de ce fichier ne fait
# jamais confiance à un identifiant de classe/matière envoyé par le
# téléphone sans vérifier au préalable qu'il correspond bien à une
# affectation du professeur authentifié (section 11 du cahier des
# charges : permissions vérifiées côté serveur, jamais côté client).
# =========================================================================
def _affectations_professeur(professeur_id):
    return Affectation.query.filter_by(professeur_id=professeur_id, active=True).all()


def _affectation_autorisee(affectation_id, professeur_id):
    """Renvoie l'Affectation si elle est active ET appartient bien au professeur connecté, sinon None."""
    affectation = db.session.get(Affectation, affectation_id)
    if not affectation or not affectation.active or affectation.professeur_id != professeur_id:
        return None
    return affectation


@bp.route("/classes", methods=["GET"])
@jeton_requis
@role_requis("professeur")
def classes():
    """
    Classes du professeur connecté, avec pour chacune uniquement SES
    matières affectées (jamais toutes les matières de la classe) — une
    même classe peut apparaître avec plusieurs matières si le
    professeur y enseigne plusieurs disciplines.
    """
    affectations = _affectations_professeur(g.api_utilisateur.professeur_id)
    par_classe = {}
    for a in affectations:
        entree = par_classe.setdefault(a.classe_id, {
            "id": a.classe_id, "nom": a.classe.nom, "effectif": a.classe.effectif, "matieres": [],
        })
        entree["matieres"].append({
            "affectation_id": a.id, "matiere_id": a.matiere_id,
            "matiere_nom": a.matiere.nom, "coefficient": a.coefficient,
        })
    return jsonify(list(par_classe.values()))


@bp.route("/classes/<int:classe_id>/matieres", methods=["GET"])
@jeton_requis
@role_requis("professeur")
def matieres_classe(classe_id):
    affectations = Affectation.query.filter_by(
        classe_id=classe_id, professeur_id=g.api_utilisateur.professeur_id, active=True,
    ).all()
    if not affectations:
        return _erreur("Aucune matière affectée dans cette classe.", 403)
    return jsonify([
        {"affectation_id": a.id, "matiere_id": a.matiere_id, "matiere_nom": a.matiere.nom, "coefficient": a.coefficient}
        for a in affectations
    ])


@bp.route("/classes/<int:classe_id>/eleves", methods=["GET"])
@jeton_requis
@role_requis("professeur")
def eleves_classe(classe_id):
    # Le professeur doit avoir AU MOINS une affectation active dans
    # cette classe pour en consulter la liste d'élèves — peu importe
    # laquelle, la liste d'élèves est la même pour toutes ses matières
    # de cette classe.
    a_acces = Affectation.query.filter_by(
        classe_id=classe_id, professeur_id=g.api_utilisateur.professeur_id, active=True,
    ).first()
    if not a_acces:
        return _erreur("Classe non autorisée.", 403)

    eleves = Eleve.query.filter_by(classe_id=classe_id).order_by(Eleve.nom, Eleve.prenoms).all()
    return jsonify([
        {"id": e.id, "matricule": e.matricule, "nom": e.nom, "prenoms": e.prenoms, "sexe": e.sexe}
        for e in eleves
    ])


@bp.route("/trimestres", methods=["GET"])
@jeton_requis
def trimestres():
    """Trimestres de l'année scolaire active — utilisés pour construire le sélecteur de trimestre côté mobile."""
    return jsonify([
        {"id": t.id, "numero": t.numero, "libelle": f"{t.numero}er trimestre" if t.numero == 1 else f"{t.numero}e trimestre"}
        for t in trimestres_annee_active()
    ])


# =========================================================================
# Notes — mêmes règles métier que la saisie web (routes_professeur.py) :
# note 0-20, une seule note par (élève, affectation, trimestre) garantie
# par la contrainte d'unicité en base, journal des modifications
# (AuditLog) avec ancienne/nouvelle valeur.
# =========================================================================
@bp.route("/notes", methods=["GET"])
@jeton_requis
@role_requis("professeur")
def lister_notes():
    affectation_id = request.args.get("affectation_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    if not affectation_id or not trimestre_id:
        return _erreur("Paramètres affectation_id et trimestre_id requis.", 400)

    affectation = _affectation_autorisee(affectation_id, g.api_utilisateur.professeur_id)
    if not affectation:
        return _erreur("Affectation non autorisée.", 403)
    trimestre = db.session.get(Trimestre, trimestre_id)
    if not trimestre:
        return _erreur("Trimestre introuvable.", 404)

    eleves = Eleve.query.filter_by(classe_id=affectation.classe_id).order_by(Eleve.nom, Eleve.prenoms).all()
    notes_existantes = {
        n.eleve_id: n.valeur
        for n in Note.query.filter_by(affectation_id=affectation_id, trimestre_id=trimestre_id).all()
    }
    return jsonify([
        {
            "eleve_id": e.id, "nom": e.nom, "prenoms": e.prenoms,
            "note": notes_existantes.get(e.id),
        }
        for e in eleves
    ])


@bp.route("/notes", methods=["POST"])
@jeton_requis
@role_requis("professeur")
def enregistrer_notes():
    """
    Enregistrement en lot : {"affectation_id":, "trimestre_id":,
    "notes": [{"eleve_id":, "valeur":}, ...]}. Chaque note est validée
    indépendamment (une note refusée n'empêche pas les autres d'être
    enregistrées) et la réponse détaille le résultat ligne par ligne,
    pour que l'application mobile affiche précisément ce qui a été
    enregistré et ce qui ne l'a pas été.
    """
    donnees = request.get_json(silent=True) or {}
    affectation_id = donnees.get("affectation_id")
    trimestre_id = donnees.get("trimestre_id")
    lignes = donnees.get("notes") or []

    affectation = _affectation_autorisee(affectation_id, g.api_utilisateur.professeur_id)
    if not affectation:
        return _erreur("Affectation non autorisée.", 403)
    trimestre = db.session.get(Trimestre, trimestre_id)
    if not trimestre:
        return _erreur("Trimestre introuvable.", 404)

    eleves_de_la_classe = {e.id for e in Eleve.query.filter_by(classe_id=affectation.classe_id).all()}
    resultats = []

    for ligne in lignes:
        eleve_id = ligne.get("eleve_id")
        valeur_brute = ligne.get("valeur")

        if eleve_id not in eleves_de_la_classe:
            resultats.append({"eleve_id": eleve_id, "statut": "erreur", "message": "Élève hors de cette classe."})
            continue
        try:
            valeur = float(valeur_brute)
        except (TypeError, ValueError):
            resultats.append({"eleve_id": eleve_id, "statut": "erreur", "message": "Valeur non numérique."})
            continue
        if not (0 <= valeur <= 20):
            resultats.append({"eleve_id": eleve_id, "statut": "erreur", "message": "La note doit être comprise entre 0 et 20."})
            continue

        try:
            note = Note.query.filter_by(
                eleve_id=eleve_id, affectation_id=affectation_id, trimestre_id=trimestre_id
            ).first()
            if note:
                if note.valeur != valeur:
                    db.session.add(AuditLog(
                        table_cible="note", enregistrement_id=note.id, champ="valeur",
                        ancienne_valeur=str(note.valeur), nouvelle_valeur=str(valeur),
                        auteur_id=g.api_utilisateur.id,
                    ))
                    note.valeur = valeur
            else:
                note = Note(eleve_id=eleve_id, affectation_id=affectation_id,
                            trimestre_id=trimestre_id, valeur=valeur)
                db.session.add(note)
                db.session.flush()
                db.session.add(AuditLog(
                    table_cible="note", enregistrement_id=note.id, champ="valeur",
                    ancienne_valeur=None, nouvelle_valeur=str(valeur),
                    auteur_id=g.api_utilisateur.id,
                ))
            db.session.commit()
            resultats.append({"eleve_id": eleve_id, "statut": "enregistree", "valeur": valeur})
        except IntegrityError:
            # Double envoi (connexion mobile instable qui réémet la même
            # requête) : la note a été créée entre-temps par l'autre
            # envoi. On annule cet essai et on relit la valeur réelle en
            # base plutôt que de renvoyer une erreur trompeuse — la
            # contrainte d'unicité garantit qu'aucun doublon n'a pu être
            # créé de toute façon.
            db.session.rollback()
            note_existante = Note.query.filter_by(
                eleve_id=eleve_id, affectation_id=affectation_id, trimestre_id=trimestre_id
            ).first()
            resultats.append({
                "eleve_id": eleve_id, "statut": "deja_enregistree",
                "valeur": note_existante.valeur if note_existante else None,
            })

    return jsonify({"resultats": resultats})


@bp.route("/notes/<int:note_id>", methods=["PUT"])
@jeton_requis
@role_requis("professeur")
def modifier_note(note_id):
    """Modification d'UNE note déjà existante — l'élève reste le même, seule la valeur peut changer."""
    note = db.session.get(Note, note_id)
    if not note:
        return _erreur("Note introuvable.", 404)
    affectation = _affectation_autorisee(note.affectation_id, g.api_utilisateur.professeur_id)
    if not affectation:
        return _erreur("Cette note ne vous appartient pas.", 403)

    donnees = request.get_json(silent=True) or {}
    try:
        valeur = float(donnees.get("valeur"))
    except (TypeError, ValueError):
        return _erreur("Valeur non numérique.", 400)
    if not (0 <= valeur <= 20):
        return _erreur("La note doit être comprise entre 0 et 20.", 400)

    if note.valeur != valeur:
        db.session.add(AuditLog(
            table_cible="note", enregistrement_id=note.id, champ="valeur",
            ancienne_valeur=str(note.valeur), nouvelle_valeur=str(valeur),
            auteur_id=g.api_utilisateur.id,
        ))
        note.valeur = valeur
        db.session.commit()

    return jsonify({"eleve_id": note.eleve_id, "statut": "enregistree", "valeur": valeur})


# =========================================================================
# Pointage des élèves (Assiduité) — mêmes règles que le Volet 1 du
# module web (app/routes_pointage.py) : un professeur ne pointe que ses
# propres créneaux, jamais une date future, présent = suppression de
# toute absence déjà enregistrée sur ce créneau/cette date.
#
# NB : il n'existe pas d'endpoint mobile séparé pour les « absences » —
# dans ce système, l'absence d'un élève EST le résultat d'un pointage
# (statut absent_justifie / absent_non_justifie sur un créneau), il n'y
# a pas de second objet métier distinct à exposer. Le pointage des
# PROFESSEURS eux-mêmes (AbsenceProfesseur) reste volontairement réservé
# à l'administration, jamais accessible depuis l'API mobile : un
# professeur ne doit pas pouvoir s'auto-déclarer présent ou absent, ce
# qui viderait le contrôle de son sens (règle déjà en place côté web,
# conservée à l'identique ici).
# =========================================================================
def _jour_de_date(date_str):
    return JOURS_SEMAINE[datetime.strptime(date_str, "%d/%m/%Y").weekday()]


@bp.route("/emploi-du-temps", methods=["GET"])
@jeton_requis
@role_requis("professeur")
def emploi_du_temps_jour():
    date_jour = request.args.get("date") or datetime.now().strftime("%d/%m/%Y")
    try:
        jour_semaine = _jour_de_date(date_jour)
    except ValueError:
        return _erreur("Date invalide (format attendu jj/mm/aaaa).", 400)

    creneaux = (
        EmploiDuTemps.query.filter_by(professeur_id=g.api_utilisateur.professeur_id, jour=jour_semaine)
        .order_by(EmploiDuTemps.heure_debut).all()
    )
    resultat = []
    for c in creneaux:
        deja_pointe = Assiduite.query.filter_by(emploi_du_temps_id=c.id, date=date_jour).first() is not None
        resultat.append({
            "emploi_du_temps_id": c.id, "classe_id": c.classe_id, "classe_nom": c.classe.nom,
            "matiere_nom": c.matiere.nom, "heure_debut": c.heure_debut, "heure_fin": c.heure_fin,
            "deja_pointe": deja_pointe,
        })
    return jsonify({"date": date_jour, "jour": jour_semaine, "creneaux": resultat})


@bp.route("/pointages", methods=["GET"])
@jeton_requis
@role_requis("professeur")
def lister_pointage():
    emploi_du_temps_id = request.args.get("emploi_du_temps_id", type=int)
    date_jour = request.args.get("date")
    if not emploi_du_temps_id or not date_jour:
        return _erreur("Paramètres emploi_du_temps_id et date requis.", 400)

    creneau = db.session.get(EmploiDuTemps, emploi_du_temps_id)
    if not creneau or creneau.professeur_id != g.api_utilisateur.professeur_id:
        return _erreur("Créneau non autorisé.", 403)

    eleves = Eleve.query.filter_by(classe_id=creneau.classe_id).order_by(Eleve.nom, Eleve.prenoms).all()
    statuts = {}
    for a in Assiduite.query.filter_by(emploi_du_temps_id=emploi_du_temps_id, date=date_jour).all():
        statuts[a.eleve_id] = "absent_justifie" if a.justifiee else "absent_non_justifie"

    return jsonify([
        {"eleve_id": e.id, "nom": e.nom, "prenoms": e.prenoms, "statut": statuts.get(e.id, "present")}
        for e in eleves
    ])


@bp.route("/pointages", methods=["POST"])
@jeton_requis
@role_requis("professeur")
def enregistrer_pointage():
    """
    Corps attendu : {"emploi_du_temps_id":, "date": "jj/mm/aaaa",
    "pointages": [{"eleve_id":, "statut": "present"|"absent_justifie"|"absent_non_justifie"}]}.
    """
    donnees = request.get_json(silent=True) or {}
    emploi_du_temps_id = donnees.get("emploi_du_temps_id")
    date_jour = donnees.get("date") or ""
    lignes = donnees.get("pointages") or []

    creneau = db.session.get(EmploiDuTemps, emploi_du_temps_id)
    if not creneau or creneau.professeur_id != g.api_utilisateur.professeur_id:
        return _erreur("Créneau non autorisé.", 403)

    try:
        date_saisie = datetime.strptime(date_jour, "%d/%m/%Y")
    except ValueError:
        return _erreur("Date invalide (format attendu jj/mm/aaaa).", 400)
    if date_saisie.date() > datetime.now().date():
        return _erreur("Impossible de pointer une date future.", 400)

    eleves_de_la_classe = {e.id for e in Eleve.query.filter_by(classe_id=creneau.classe_id).all()}
    resultats = []

    for ligne in lignes:
        eleve_id = ligne.get("eleve_id")
        statut = ligne.get("statut", "present")
        if eleve_id not in eleves_de_la_classe:
            resultats.append({"eleve_id": eleve_id, "statut": "erreur", "message": "Élève hors de cette classe."})
            continue
        if statut not in ("present", "absent_justifie", "absent_non_justifie"):
            resultats.append({"eleve_id": eleve_id, "statut": "erreur", "message": "Statut invalide."})
            continue

        existant = Assiduite.query.filter_by(
            eleve_id=eleve_id, emploi_du_temps_id=emploi_du_temps_id, date=date_jour
        ).first()

        if statut == "present":
            if existant:
                db.session.delete(existant)
        else:
            justifiee = (statut == "absent_justifie")
            if existant:
                existant.justifiee = justifiee
            else:
                db.session.add(Assiduite(
                    eleve_id=eleve_id, emploi_du_temps_id=emploi_du_temps_id,
                    date=date_jour, justifiee=justifiee,
                ))
        resultats.append({"eleve_id": eleve_id, "statut": "enregistre"})

    db.session.commit()
    return jsonify({"resultats": resultats})
