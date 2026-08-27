"""
Portail Secrétariat — accès de consultation, réservé au rôle
"secretaire" (compte créé par l'administrateur depuis Admin > Direction,
comme les comptes Directeur/Censeur/Chef d'établissement).

Elle peut consulter : la liste des élèves, la liste des professeurs, et
tout le module Scolarité (montants détaillés, échéanciers, historique
des paiements, fiche complète d'un élève, vérification de reçus — voir
ROLES_CONSULTATION dans routes_scolarite.py). Aucune création,
modification ou suppression n'est possible depuis ce rôle : chaque
route d'écriture du module Scolarité reste vérifiée séparément
(role_required("admin") ou contrôle interne "role == admin"), donc
l'ajouter à ROLES_CONSULTATION ne lui donne accès qu'en lecture. Les
notes, bulletins et absences restent hors de son périmètre.
"""
from flask import Blueprint, render_template, request
from .models import db, Eleve
from .auth import role_required
from .utils import classes_ordonnees, professeurs_annee_active, eleves_annee_active

bp = Blueprint("secretariat", __name__, url_prefix="/secretariat")


@bp.route("/")
@role_required("secretaire")
def accueil():
    return render_template("secretariat/accueil.html")


@bp.route("/eleves")
@role_required("secretaire")
def eleves():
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
        "secretariat/eleves.html", eleves=pagination.items, pagination=pagination,
        classes=classes_ordonnees(), classe_id=classe_id, recherche=recherche,
    )


@bp.route("/professeurs")
@role_required("secretaire")
def professeurs():
    return render_template("secretariat/professeurs.html", professeurs=professeurs_annee_active())
