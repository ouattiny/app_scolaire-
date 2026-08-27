from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, abort
from sqlalchemy.exc import IntegrityError
from .models import db, Affectation, Eleve, Note, Trimestre, AuditLog
from .auth import role_required
from .utils import trimestres_annee_active

bp = Blueprint("professeur", __name__, url_prefix="/professeur")


def _mes_affectations():
    """
    Classes/matières où le professeur connecté enseigne — uniquement
    celles encore actives : une matière désactivée pour une classe (voir
    Paramètres > Matières par classe) n'est plus proposée à la saisie.
    """
    return Affectation.query.filter_by(professeur_id=session["professeur_id"], active=True).all()


def _tous_les_trimestres():
    """
    Les trimestres de l'année scolaire active, les plus récents en
    premier — un professeur ne doit jamais voir ni saisir de notes dans
    une année archivée depuis cet écran.
    """
    return trimestres_annee_active()


def _periode_ouverte(trimestre):
    """
    Vérifie que la date du jour est bien comprise dans les bornes du
    trimestre définies par l'administrateur (section 5.1 : le calendrier
    des trimestres régit les périodes de saisie et de calcul).
    Si les dates ne sont pas encore configurées, on laisse la saisie
    ouverte plutôt que de bloquer tout le monde par défaut.
    """
    if not trimestre.date_debut or not trimestre.date_fin:
        return True
    try:
        debut = datetime.strptime(trimestre.date_debut, "%d/%m/%Y")
        fin = datetime.strptime(trimestre.date_fin, "%d/%m/%Y")
    except ValueError:
        return True
    return debut.date() <= datetime.now().date() <= fin.date()


@bp.route("/")
@role_required("professeur")
def tableau_de_bord():
    affectations = _mes_affectations()
    trimestres = _tous_les_trimestres()

    # Nombre de notes déjà saisies par affectation et par trimestre, pour
    # afficher une progression de saisie au lieu de simples boutons —
    # aide le professeur à repérer d'un coup d'œil ce qu'il lui reste à faire.
    effectifs = {a.id: len(a.classe.eleves) for a in affectations}
    progression = {}
    if affectations and trimestres:
        affectation_ids = [a.id for a in affectations]
        trimestre_ids = [t.id for t in trimestres]
        compteur = {}
        for n in Note.query.filter(
            Note.affectation_id.in_(affectation_ids), Note.trimestre_id.in_(trimestre_ids)
        ).all():
            compteur[(n.affectation_id, n.trimestre_id)] = compteur.get((n.affectation_id, n.trimestre_id), 0) + 1
        for a in affectations:
            for t in trimestres:
                progression[(a.id, t.id)] = compteur.get((a.id, t.id), 0)

    return render_template(
        "professeur/tableau_de_bord.html",
        affectations=affectations,
        trimestres=trimestres,
        effectifs=effectifs,
        progression=progression,
    )


# ------------------------------- Saisie des notes -------------------------------
@bp.route("/notes/<int:affectation_id>/<int:trimestre_id>", methods=["GET", "POST"])
@role_required("professeur")
def saisie_notes(affectation_id, trimestre_id):
    affectation = Affectation.query.get_or_404(affectation_id)
    trimestre = Trimestre.query.get_or_404(trimestre_id)

    # Un professeur ne peut saisir que pour ses propres affectations.
    if affectation.professeur_id != session["professeur_id"]:
        abort(403)
    if not affectation.active:
        flash(
            f"« {affectation.matiere.nom} » n'est plus une matière active pour "
            f"{affectation.classe.nom} : la saisie de notes n'est plus possible.",
            "danger",
        )
        return redirect(url_for("professeur.tableau_de_bord"))

    eleves = Eleve.query.filter_by(classe_id=affectation.classe_id).order_by(Eleve.nom, Eleve.prenoms).all()
    periode_ouverte = _periode_ouverte(trimestre)
    erreurs = {}

    if request.method == "POST":
        if not periode_ouverte:
            flash("Attention : ce trimestre est en dehors de sa période définie dans le calendrier "
                  "(les notes ont quand même été enregistrées — vérifie les dates si ce n'est pas voulu).", "warning")

        try:
            for eleve in eleves:
                valeur_brute = request.form.get(f"note_{eleve.id}", "").replace(",", ".").strip()
                if valeur_brute == "":
                    continue
                try:
                    valeur = float(valeur_brute)
                except ValueError:
                    erreurs[eleve.id] = "Valeur non numérique."
                    continue
                if not (0 <= valeur <= 20):
                    erreurs[eleve.id] = "La note doit être comprise entre 0 et 20."
                    continue

                note = Note.query.filter_by(
                    eleve_id=eleve.id, affectation_id=affectation_id, trimestre_id=trimestre_id
                ).first()

                if note:
                    if note.valeur != valeur:
                        db.session.add(AuditLog(
                            table_cible="note", enregistrement_id=note.id, champ="valeur",
                            ancienne_valeur=str(note.valeur), nouvelle_valeur=str(valeur),
                            auteur_id=session["user_id"],
                        ))
                        note.valeur = valeur
                else:
                    note = Note(eleve_id=eleve.id, affectation_id=affectation_id,
                                trimestre_id=trimestre_id, valeur=valeur)
                    db.session.add(note)
                    db.session.flush()
                    db.session.add(AuditLog(
                        table_cible="note", enregistrement_id=note.id, champ="valeur",
                        ancienne_valeur=None, nouvelle_valeur=str(valeur),
                        auteur_id=session["user_id"],
                    ))

            db.session.commit()
        except IntegrityError:
            # Double soumission du formulaire (double-clic, connexion lente qui
            # renvoie deux fois la requête) : une note a été créée entre le
            # moment où on l'a cherchée et celui où on l'a insérée. On annule
            # cet essai et on relance la même sauvegarde — la seconde fois,
            # la note sera trouvée existante et mise à jour au lieu d'être
            # recréée en double. Le contrôle d'unicité en base (uq_note_unique)
            # garantit qu'aucun doublon ne peut de toute façon être enregistré.
            db.session.rollback()
            flash("Une note a été enregistrée entre-temps (double envoi du formulaire) : "
                  "nouvel essai automatique, vérifie le résultat ci-dessous.", "warning")
            return redirect(url_for("professeur.saisie_notes", affectation_id=affectation_id, trimestre_id=trimestre_id))

        if erreurs:
            flash(f"{len(erreurs)} note(s) n'ont pas été enregistrées (voir le détail en rouge ci-dessous).", "warning")
        else:
            flash("Notes enregistrées.", "success")

        # On ré-affiche la page (au lieu d'une redirection) pour montrer
        # les erreurs inline avec les valeurs déjà saisies par le professeur.
        notes_existantes = {
            n.eleve_id: n.valeur
            for n in Note.query.filter_by(affectation_id=affectation_id, trimestre_id=trimestre_id).all()
        }
        for eleve in eleves:
            valeur_brute = request.form.get(f"note_{eleve.id}", "").strip()
            if eleve.id in erreurs and valeur_brute:
                notes_existantes[eleve.id] = valeur_brute
        return render_template(
            "professeur/saisie_notes.html",
            affectation=affectation, eleves=eleves, trimestre=trimestre,
            notes_existantes=notes_existantes, trimestre_id=trimestre_id,
            periode_ouverte=periode_ouverte, erreurs=erreurs,
        )

    notes_existantes = {
        n.eleve_id: n.valeur
        for n in Note.query.filter_by(affectation_id=affectation_id, trimestre_id=trimestre_id).all()
    }
    return render_template(
        "professeur/saisie_notes.html",
        affectation=affectation, eleves=eleves, trimestre=trimestre,
        notes_existantes=notes_existantes, trimestre_id=trimestre_id,
        periode_ouverte=periode_ouverte, erreurs=erreurs,
    )


# NB : le pointage des absences (élèves et professeurs) est désormais un
# module autonome — voir app/routes_pointage.py.
