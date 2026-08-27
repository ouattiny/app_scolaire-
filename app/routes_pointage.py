"""
Module Pointage — autonome, en deux volets (section 5.1 du cahier des
charges, étendu au pointage des professeurs) :
  - Pointage des ÉLÈVES : fait par le professeur, créneau par créneau,
    en s'appuyant sur l'emploi du temps réel.
  - Pointage des PROFESSEURS : fait par l'administration (un professeur
    ne peut pas s'auto-pointer absent), sur la base du même emploi du
    temps, pour suivre les cours non assurés. Un professeur qui n'a fait
    aucun pointage de ses élèves une fois la journée terminée est marqué
    automatiquement absent (non justifié) sur ce créneau.
"""
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, abort
from .utils import classes_ordonnees, trimestres_annee_active
from .models import db, Eleve, EmploiDuTemps, Assiduite, AbsenceProfesseur, Classe, Trimestre, Etablissement
from .auth import role_required, login_required
from .annee import annee_active_id

bp = Blueprint("pointage", __name__, url_prefix="/pointage")

JOURS_SEMAINE = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]

MOTIF_ABSENCE_AUTO = "Absence automatique : aucun pointage des élèves n'a été effectué pour ce créneau."


def _jour_de_date(date_str):
    return JOURS_SEMAINE[datetime.strptime(date_str, "%d/%m/%Y").weekday()]


def _date_aujourdhui():
    return datetime.now().strftime("%d/%m/%Y")


def _dans_periode(date_str, trimestre):
    """Vérifie qu'une date jj/mm/aaaa tombe dans les bornes d'un trimestre."""
    if not trimestre or not trimestre.date_debut or not trimestre.date_fin:
        return True
    try:
        d = datetime.strptime(date_str, "%d/%m/%Y")
        deb = datetime.strptime(trimestre.date_debut, "%d/%m/%Y")
        fin = datetime.strptime(trimestre.date_fin, "%d/%m/%Y")
        return deb.date() <= d.date() <= fin.date()
    except ValueError:
        return True


def traiter_absences_automatiques(nb_jours=30):
    """
    Pour chaque journée déjà terminée (hier et avant, sur une fenêtre de
    `nb_jours`), marque automatiquement absent (non justifié) tout
    professeur qui avait un créneau ce jour-là mais n'a pointé AUCUN de
    ses élèves — preuve qu'il n'a pas fait cours ou n'a pas rempli son
    obligation de pointage. Idempotent : ne crée jamais de doublon, donc
    peut être appelée à chaque affichage des pages de pointage sans risque.

    Ne considère que l'emploi du temps de l'ANNÉE ACTIVE (via la classe
    du créneau) : sans ce filtre, chaque affichage rechargerait aussi
    l'emploi du temps de toutes les années archivées pour rien — un
    volume qui ne fait que grossir d'année en année.
    """
    creneaux = EmploiDuTemps.query.join(Classe).filter(Classe.annee_scolaire_id == annee_active_id()).all()
    if not creneaux:
        return

    aujourdhui = datetime.now().date()
    a_creer = []

    for jours_avant in range(1, nb_jours + 1):
        date_a_verifier = aujourdhui - timedelta(days=jours_avant)
        jour_semaine = JOURS_SEMAINE[date_a_verifier.weekday()]
        date_str = date_a_verifier.strftime("%d/%m/%Y")

        creneaux_du_jour = [c for c in creneaux if c.jour == jour_semaine]
        if not creneaux_du_jour:
            continue

        for creneau in creneaux_du_jour:
            pointage_fait = Assiduite.query.filter_by(
                emploi_du_temps_id=creneau.id, date=date_str
            ).first()
            if pointage_fait:
                continue
            deja_marque = AbsenceProfesseur.query.filter_by(
                professeur_id=creneau.professeur_id, emploi_du_temps_id=creneau.id, date=date_str
            ).first()
            if deja_marque:
                continue
            a_creer.append(AbsenceProfesseur(
                professeur_id=creneau.professeur_id, emploi_du_temps_id=creneau.id,
                date=date_str, justifiee=False, motif=MOTIF_ABSENCE_AUTO,
            ))

    if a_creer:
        db.session.add_all(a_creer)
        db.session.commit()


# ------------------------------- Page d'entrée du module -------------------------------
@bp.route("/")
@login_required
def accueil():
    if session.get("role") == "admin":
        traiter_absences_automatiques()
        return render_template("pointage/accueil_admin.html")
    return redirect(url_for("pointage.eleves_jour"))


# =========================================================================
# VOLET 1 — Pointage des élèves (professeur)
# =========================================================================
@bp.route("/eleves")
@role_required("professeur")
def eleves_jour():
    """Liste les créneaux du professeur pour une date donnée, à pointer."""
    date_jour = request.args.get("date", _date_aujourdhui())
    try:
        jour_semaine = _jour_de_date(date_jour)
    except ValueError:
        flash("Date invalide.", "danger")
        date_jour = _date_aujourdhui()
        jour_semaine = _jour_de_date(date_jour)

    creneaux = (
        EmploiDuTemps.query.filter_by(professeur_id=session["professeur_id"], jour=jour_semaine)
        .order_by(EmploiDuTemps.heure_debut).all()
    )
    deja_pointes = set()
    for c in creneaux:
        if Assiduite.query.filter_by(emploi_du_temps_id=c.id, date=date_jour).first():
            deja_pointes.add(c.id)

    return render_template(
        "pointage/eleves_jour.html",
        date_jour=date_jour, jour_semaine=jour_semaine, creneaux=creneaux, deja_pointes=deja_pointes,
    )


@bp.route("/eleves/<int:emploi_du_temps_id>/<path:date_jour>", methods=["GET", "POST"])
@role_required("professeur")
def pointer_eleves(emploi_du_temps_id, date_jour):
    creneau = EmploiDuTemps.query.get_or_404(emploi_du_temps_id)
    if creneau.professeur_id != session["professeur_id"]:
        abort(403)

    try:
        date_saisie = datetime.strptime(date_jour, "%d/%m/%Y")
    except ValueError:
        flash("Date invalide (format attendu jj/mm/aaaa).", "danger")
        return redirect(url_for("pointage.eleves_jour"))

    if date_saisie.date() > datetime.now().date():
        flash("Impossible de pointer une date future.", "danger")
        return redirect(url_for("pointage.eleves_jour"))

    jour_reel = JOURS_SEMAINE[date_saisie.weekday()]
    if creneau.jour != jour_reel:
        flash(f"Attention : ce créneau est prévu le {creneau.jour}, "
              f"or le {date_jour} est un {jour_reel}. Vérifiez la date.", "warning")

    eleves = Eleve.query.filter_by(classe_id=creneau.classe_id).order_by(Eleve.nom, Eleve.prenoms).all()

    if request.method == "POST":
        for eleve in eleves:
            statut = request.form.get(f"statut_{eleve.id}", "present")
            existant = Assiduite.query.filter_by(
                eleve_id=eleve.id, emploi_du_temps_id=emploi_du_temps_id, date=date_jour
            ).first()

            if statut == "present":
                if existant:
                    db.session.delete(existant)
                continue

            justifiee = (statut == "absent_justifie")
            if existant:
                existant.justifiee = justifiee
            else:
                db.session.add(Assiduite(
                    eleve_id=eleve.id, emploi_du_temps_id=emploi_du_temps_id,
                    date=date_jour, justifiee=justifiee,
                ))
        db.session.commit()
        flash("Pointage enregistré.", "success")
        return redirect(url_for("pointage.eleves_jour", date=date_jour))

    statuts_existants = {}
    for a in Assiduite.query.filter_by(emploi_du_temps_id=emploi_du_temps_id, date=date_jour).all():
        statuts_existants[a.eleve_id] = "absent_justifie" if a.justifiee else "absent_non_justifie"

    return render_template(
        "pointage/pointer_eleves.html", creneau=creneau, eleves=eleves,
        date_jour=date_jour, statuts_existants=statuts_existants,
    )


@bp.route("/eleves/historique")
@role_required("admin")
def eleves_historique():
    """
    Bilan des heures d'absence élèves, par classe et par trimestre, avec
    possibilité de cocher chaque absence comme justifiée ou non.
    """
    classe_id = request.args.get("classe_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()

    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    absences = []
    if classe_choisie:
        creneaux_ids = [c.id for c in EmploiDuTemps.query.filter_by(classe_id=classe_choisie.id).all()]
        toutes = (
            Assiduite.query.filter(Assiduite.emploi_du_temps_id.in_(creneaux_ids))
            .order_by(Assiduite.date.desc()).all()
        )
        absences = [a for a in toutes if _dans_periode(a.date, trimestre_choisi)]

    return render_template(
        "pointage/eleves_historique.html",
        classes=classes, classe_choisie=classe_choisie,
        trimestres=trimestres, trimestre_choisi=trimestre_choisi, absences=absences,
    )


@bp.route("/eleves/<int:absence_id>/justifier", methods=["POST"])
@role_required("admin")
def eleves_justifier(absence_id):
    absence = Assiduite.query.get_or_404(absence_id)
    absence.justifiee = request.form.get("justifiee") == "1"
    db.session.commit()
    return redirect(request.referrer or url_for("pointage.eleves_historique"))


@bp.route("/eleves/imprimer/<int:classe_id>/<int:trimestre_id>")
@role_required("admin")
def eleves_imprimer(classe_id, trimestre_id):
    classe = Classe.query.get_or_404(classe_id)
    trimestre = Trimestre.query.get_or_404(trimestre_id)
    etablissement = Etablissement.query.first()

    creneaux_ids = [c.id for c in EmploiDuTemps.query.filter_by(classe_id=classe.id).all()]
    toutes = Assiduite.query.filter(Assiduite.emploi_du_temps_id.in_(creneaux_ids)).all()
    absences = [a for a in toutes if _dans_periode(a.date, trimestre)]
    absences.sort(key=lambda a: (a.eleve.nom, a.eleve.prenoms))

    return render_template(
        "pointage/eleves_imprimer.html",
        classe=classe, trimestre=trimestre, absences=absences, etablissement=etablissement,
    )


# =========================================================================
# VOLET 2 — Pointage des professeurs (administration)
# =========================================================================
@bp.route("/professeurs", methods=["GET", "POST"])
@role_required("admin")
def professeurs_jour():
    traiter_absences_automatiques()
    date_jour = request.values.get("date", _date_aujourdhui())
    try:
        jour_semaine = _jour_de_date(date_jour)
    except ValueError:
        flash("Date invalide.", "danger")
        date_jour = _date_aujourdhui()
        jour_semaine = _jour_de_date(date_jour)

    creneaux = (
        EmploiDuTemps.query.filter_by(jour=jour_semaine)
        .order_by(EmploiDuTemps.heure_debut).all()
    )

    if request.method == "POST":
        for creneau in creneaux:
            statut = request.form.get(f"statut_{creneau.id}", "present")
            existant = AbsenceProfesseur.query.filter_by(
                professeur_id=creneau.professeur_id, emploi_du_temps_id=creneau.id, date=date_jour
            ).first()

            if statut == "present":
                if existant:
                    db.session.delete(existant)
                continue

            justifiee = (statut == "absent_justifie")
            motif = request.form.get(f"motif_{creneau.id}", "").strip()
            if existant:
                existant.justifiee = justifiee
                existant.motif = motif
            else:
                db.session.add(AbsenceProfesseur(
                    professeur_id=creneau.professeur_id, emploi_du_temps_id=creneau.id,
                    date=date_jour, justifiee=justifiee, motif=motif,
                    pointee_par_id=session["user_id"],
                ))
        db.session.commit()
        flash("Pointage des professeurs enregistré.", "success")
        return redirect(url_for("pointage.professeurs_jour", date=date_jour))

    statuts_existants = {}
    for a in AbsenceProfesseur.query.filter_by(date=date_jour).all():
        statuts_existants[a.emploi_du_temps_id] = {
            "statut": "absent_justifie" if a.justifiee else "absent_non_justifie",
            "motif": a.motif or "",
        }

    return render_template(
        "pointage/professeurs_jour.html",
        date_jour=date_jour, jour_semaine=jour_semaine, creneaux=creneaux,
        statuts_existants=statuts_existants,
    )


@bp.route("/professeurs/historique")
@role_required("admin")
def professeurs_historique():
    """Bilan des heures d'absence des professeurs, sur une liste unique, par trimestre."""
    traiter_absences_automatiques()
    trimestre_id = request.args.get("trimestre_id", type=int)
    trimestres = trimestres_annee_active()
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    toutes = AbsenceProfesseur.query.order_by(AbsenceProfesseur.date.desc()).all()
    absences = [a for a in toutes if _dans_periode(a.date, trimestre_choisi)]

    return render_template(
        "pointage/professeurs_historique.html",
        trimestres=trimestres, trimestre_choisi=trimestre_choisi, absences=absences,
    )


@bp.route("/professeurs/<int:absence_id>/justifier", methods=["POST"])
@role_required("admin")
def professeurs_justifier(absence_id):
    absence = AbsenceProfesseur.query.get_or_404(absence_id)
    absence.justifiee = request.form.get("justifiee") == "1"
    db.session.commit()
    return redirect(request.referrer or url_for("pointage.professeurs_historique"))


@bp.route("/professeurs/imprimer/<int:trimestre_id>")
@role_required("admin")
def professeurs_imprimer(trimestre_id):
    traiter_absences_automatiques()
    trimestre = Trimestre.query.get_or_404(trimestre_id)
    etablissement = Etablissement.query.first()

    toutes = (
        AbsenceProfesseur.query.join(EmploiDuTemps).join(Classe)
        .filter(Classe.annee_scolaire_id == trimestre.annee_scolaire_id)
        .all()
    )
    absences = [a for a in toutes if _dans_periode(a.date, trimestre)]
    absences.sort(key=lambda a: (a.professeur.nom, a.date))

    return render_template(
        "pointage/professeurs_imprimer.html",
        trimestre=trimestre, absences=absences, etablissement=etablissement,
    )
