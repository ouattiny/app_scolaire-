"""
Module Emploi du temps — autonome (section 5.1 du cahier des charges).
Gestion par l'administrateur ; consultation par le professeur pour son
propre planning.
"""
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from .utils import classes_ordonnees, appartient_a_annee_active
from .models import db, Classe, Affectation, EmploiDuTemps
from .auth import role_required, login_required

bp = Blueprint("emploi", __name__, url_prefix="/emploi-du-temps")

JOURS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi"]


# ------------------------------- Vue administrateur -------------------------------
@bp.route("/", methods=["GET"])
@role_required("admin")
def gerer():
    classe_id = request.args.get("classe_id", type=int)
    classes = classes_ordonnees()
    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)

    creneaux_par_jour = {jour: [] for jour in JOURS}
    affectations = []
    if classe_choisie:
        creneaux = (
            EmploiDuTemps.query.filter_by(classe_id=classe_choisie.id)
            .order_by(EmploiDuTemps.heure_debut).all()
        )
        for c in creneaux:
            creneaux_par_jour.setdefault(c.jour, []).append(c)
        # Un créneau ne peut être créé que pour une matière active de la
        # classe et déjà pourvue d'un professeur (sans professeur, il n'y
        # a personne pour tenir ce créneau).
        affectations = Affectation.query.filter_by(
            classe_id=classe_choisie.id, active=True
        ).filter(Affectation.professeur_id.isnot(None)).all()

    return render_template(
        "emploi/gerer.html",
        classes=classes, classe_choisie=classe_choisie,
        jours=JOURS, creneaux_par_jour=creneaux_par_jour, affectations=affectations,
    )


@bp.route("/ajouter", methods=["POST"])
@role_required("admin")
def ajouter():
    classe_id = int(request.form["classe_id"])
    classe = Classe.query.get_or_404(classe_id)
    if not appartient_a_annee_active(classe):
        flash("Cette classe appartient à une année scolaire archivée : "
              "l'emploi du temps ne peut plus être modifié.", "danger")
        return redirect(url_for("emploi.gerer"))

    affectation = Affectation.query.get_or_404(request.form["affectation_id"])
    if not affectation.active or affectation.professeur_id is None:
        flash(
            "Impossible de créer ce créneau : cette matière n'est plus active pour "
            "la classe, ou aucun professeur ne lui est assigné.",
            "danger",
        )
        return redirect(url_for("emploi.gerer", classe_id=classe_id))

    heure_debut = request.form["heure_debut"]
    heure_fin = request.form["heure_fin"]
    if heure_fin <= heure_debut:
        flash("L'heure de fin doit être après l'heure de début.", "danger")
        return redirect(url_for("emploi.gerer", classe_id=classe_id))

    db.session.add(EmploiDuTemps(
        classe_id=classe_id,
        jour=request.form["jour"],
        heure_debut=heure_debut,
        heure_fin=heure_fin,
        matiere_id=affectation.matiere_id,
        professeur_id=affectation.professeur_id,
    ))
    db.session.commit()
    flash("Créneau ajouté à l'emploi du temps.", "success")
    return redirect(url_for("emploi.gerer", classe_id=classe_id))


@bp.route("/<int:creneau_id>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer(creneau_id):
    creneau = EmploiDuTemps.query.get_or_404(creneau_id)
    if not appartient_a_annee_active(creneau.classe):
        flash("Cette classe appartient à une année scolaire archivée : "
              "l'emploi du temps ne peut plus être modifié.", "danger")
        return redirect(url_for("emploi.gerer"))
    classe_id = creneau.classe_id
    db.session.delete(creneau)
    db.session.commit()
    flash("Créneau supprimé.", "success")
    return redirect(url_for("emploi.gerer", classe_id=classe_id))


# --------------------------------- Vue professeur ---------------------------------
@bp.route("/mon-planning")
@login_required
def mon_planning():
    if session.get("role") != "professeur":
        return redirect(url_for("emploi.gerer"))

    creneaux = (
        EmploiDuTemps.query.filter_by(professeur_id=session["professeur_id"])
        .order_by(EmploiDuTemps.jour, EmploiDuTemps.heure_debut).all()
    )
    creneaux_par_jour = {jour: [] for jour in JOURS}
    for c in creneaux:
        creneaux_par_jour.setdefault(c.jour, []).append(c)

    return render_template("emploi/mon_planning.html", jours=JOURS, creneaux_par_jour=creneaux_par_jour)
