"""
Portail Direction — accès de consultation pour le Directeur, le Censeur
et le Chef d'établissement. Aucune modification de données possible ici :
uniquement statistiques, moyennes, listes, bulletins et absences.
Les comptes sont créés et gérés exclusivement par l'administrateur
(page /admin/direction).
"""
from flask import Blueprint, render_template, request
from .utils import classes_ordonnees, trimestres_annee_active
from .models import Classe, Eleve, Professeur, Matiere, Trimestre, EmploiDuTemps, Assiduite, AbsenceProfesseur
from .auth import role_required_any
from .annee import annee_active_id
from .calculs import classement_dense_rank, resultats_classe, moyennes_par_matiere

bp = Blueprint("direction", __name__, url_prefix="/direction")

ROLES_PORTAIL = ("directeur", "censeur", "chef_etablissement")


def _dans_periode(date_str, trimestre):
    from datetime import datetime
    if not trimestre or not trimestre.date_debut or not trimestre.date_fin:
        return True
    try:
        d = datetime.strptime(date_str, "%d/%m/%Y")
        deb = datetime.strptime(trimestre.date_debut, "%d/%m/%Y")
        fin = datetime.strptime(trimestre.date_fin, "%d/%m/%Y")
        return deb.date() <= d.date() <= fin.date()
    except ValueError:
        return True


@bp.route("/")
@role_required_any(*ROLES_PORTAIL)
def accueil():
    annee_id = annee_active_id()
    stats = {
        "nb_eleves": Eleve.query.filter_by(annee_scolaire_id=annee_id).count(),
        "nb_classes": Classe.query.filter_by(annee_scolaire_id=annee_id).count(),
        "nb_professeurs": Professeur.query.filter_by(annee_scolaire_id=annee_id).count(),
        "nb_matieres": Matiere.query.filter_by(annee_scolaire_id=annee_id).count(),
    }
    return render_template("direction/accueil.html", stats=stats)


@bp.route("/statistiques")
@role_required_any(*ROLES_PORTAIL)
def statistiques():
    trimestre_id = request.args.get("trimestre_id", type=int)
    trimestres = trimestres_annee_active()
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    lignes = []
    if trimestre_choisi:
        for classe in classes_ordonnees():
            classement = classement_dense_rank(classe.id, trimestre_choisi.id)
            resultats = resultats_classe(classe.id, trimestre_choisi.id)
            effectif = len(classement)
            admis = sum(1 for l in classement if l["moyenne"] >= 10)
            lignes.append({
                "classe": classe, "effectif": effectif,
                "moyenne_generale": resultats["moyenne_generale"],
                "moyenne_min": resultats["moyenne_min"], "moyenne_max": resultats["moyenne_max"],
                "taux_reussite": round((admis / effectif) * 100, 1) if effectif else 0,
                "admis": admis,
            })

    return render_template(
        "direction/statistiques.html",
        trimestres=trimestres, trimestre_choisi=trimestre_choisi, lignes=lignes,
    )


@bp.route("/moyennes-matieres")
@role_required_any(*ROLES_PORTAIL)
def moyennes_matieres():
    classe_id = request.args.get("classe_id", type=int)
    trimestre_id = request.args.get("trimestre_id", type=int)
    classes = classes_ordonnees()
    trimestres = trimestres_annee_active()

    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)

    lignes = []
    if classe_choisie and trimestre_choisi:
        lignes = moyennes_par_matiere(classe_choisie.id, trimestre_choisi.id)

    return render_template(
        "direction/moyennes_matieres.html",
        classes=classes, trimestres=trimestres,
        classe_choisie=classe_choisie, trimestre_choisi=trimestre_choisi, lignes=lignes,
    )


@bp.route("/listes")
@role_required_any(*ROLES_PORTAIL)
def listes():
    return render_template("direction/listes.html", classes=classes_ordonnees())


@bp.route("/bulletins")
@role_required_any(*ROLES_PORTAIL)
def bulletins():
    """Recherche d'un élève pour consulter ses bulletins (lecture seule)."""
    classe_id = request.args.get("classe_id", type=int)
    classes = classes_ordonnees()
    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)
    eleves = Eleve.query.filter_by(classe_id=classe_choisie.id).order_by(Eleve.nom, Eleve.prenoms).all() if classe_choisie else []
    trimestres = trimestres_annee_active()

    return render_template(
        "direction/bulletins.html",
        classes=classes, classe_choisie=classe_choisie, eleves=eleves, trimestres=trimestres,
    )


@bp.route("/absences")
@role_required_any(*ROLES_PORTAIL)
def absences():
    """Bilan de consultation des absences élèves et professeurs (lecture seule)."""
    from .routes_pointage import traiter_absences_automatiques
    traiter_absences_automatiques()
    trimestre_id = request.args.get("trimestre_id", type=int)
    classe_id = request.args.get("classe_id", type=int)
    trimestres = trimestres_annee_active()
    classes = classes_ordonnees()

    trimestre_choisi = Trimestre.query.get(trimestre_id) if trimestre_id else (trimestres[0] if trimestres else None)
    classe_choisie = Classe.query.get(classe_id) if classe_id else (classes[0] if classes else None)

    absences_eleves = []
    if classe_choisie:
        creneaux_ids = [c.id for c in EmploiDuTemps.query.filter_by(classe_id=classe_choisie.id).all()]
        toutes = Assiduite.query.filter(Assiduite.emploi_du_temps_id.in_(creneaux_ids)).all()
        absences_eleves = [a for a in toutes if _dans_periode(a.date, trimestre_choisi)]

    absences_profs = []
    if trimestre_choisi:
        toutes_profs = (
            AbsenceProfesseur.query.join(EmploiDuTemps).join(Classe)
            .filter(Classe.annee_scolaire_id == trimestre_choisi.annee_scolaire_id)
            .all()
        )
        absences_profs = [a for a in toutes_profs if _dans_periode(a.date, trimestre_choisi)]

    return render_template(
        "direction/absences.html",
        trimestres=trimestres, trimestre_choisi=trimestre_choisi,
        classes=classes, classe_choisie=classe_choisie,
        absences_eleves=absences_eleves, absences_profs=absences_profs,
    )
