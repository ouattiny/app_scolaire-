from flask import Blueprint, render_template, abort, request, session, flash, redirect, url_for
from .models import Etablissement, Eleve, Trimestre, Classe, Affectation, AuditLog, db
from .calculs import (
    notes_eleve_trimestre_corrigees, moyenne_generale_ponderee, rang_eleve, resultats_classe,
    heures_absence, note_conduite_auto, sanctions_et_distinctions, moyenne_annuelle,
    moyennes_des_trois_trimestres, rang_annuel_eleve,
)
from .auth import login_required
from .scolarite import verifier_droit_bulletin

bp = Blueprint("bulletin", __name__, url_prefix="/bulletin")


def _professeur_enseigne_dans(classe_id):
    """
    Vrai si le professeur connecté a au moins une affectation ACTIVE dans
    cette classe (peu importe la matière) — un professeur principal ou
    tout professeur de la classe peut consulter le bulletin complet d'un
    élève de sa classe, mais pas celui d'un élève d'une classe où il
    n'enseigne pas (ou plus : une matière désactivée ne compte plus).
    """
    return Affectation.query.filter_by(
        professeur_id=session.get("professeur_id"), classe_id=classe_id, active=True
    ).first() is not None


def _acces_bulletin_autorise(classe_id):
    """
    Contrôle d'accès explicite (ne dépend jamais uniquement des liens
    affichés dans l'interface) : l'admin et les comptes du portail
    Direction voient tous les bulletins ; un professeur ne voit que les
    bulletins des classes où il enseigne réellement.
    """
    role = session.get("role")
    if role in ("admin", "directeur", "censeur", "chef_etablissement"):
        return True
    if role == "professeur":
        return _professeur_enseigne_dans(classe_id)
    return False


def construire_donnees_bulletin(eleve_id, trimestre_id):
    """
    Construit le dictionnaire de données d'un bulletin (utilisé pour la
    prévisualisation en direct ET pour l'archivage de fin d'année, afin
    de garder une seule source de vérité pour le calcul du bulletin).
    Retourne None si l'élève ou le trimestre n'existe pas.
    """
    eleve = Eleve.query.get(eleve_id)
    trimestre = Trimestre.query.get(trimestre_id)
    if not eleve or not trimestre:
        return None

    classe = eleve.classe
    etablissement = Etablissement.query.first()

    lignes = notes_eleve_trimestre_corrigees(eleve_id, classe.id, trimestre_id)

    absences = heures_absence(eleve_id, trimestre.date_debut, trimestre.date_fin)
    conduite = note_conduite_auto(absences["total"], absences["justifiees"])

    bilan_lettres = [l for l in lignes if l["groupe"] == "Lettres"]
    bilan_sciences = [l for l in lignes if l["groupe"] == "Sciences"]
    autres = [l for l in lignes if l["groupe"] == "Autres"]

    # Moyenne trimestrielle recalculée à partir des lignes ci-dessus (donc
    # avec la conduite déjà corrigée), plutôt qu'une requête séparée qui
    # pourrait encore lire l'ancienne note de conduite en base. La ligne
    # Conduite n'a pas de coefficient et ne compte pas dans ce total.
    lignes_comptees = [l for l in lignes if not l.get("non_coefficientee")]
    total_coef = sum(l["coef"] for l in lignes_comptees)
    total_pondere = sum(l["moy_coef"] for l in lignes_comptees)
    moyenne_trim = round(total_pondere / total_coef, 2) if total_coef else 0.0

    rang, rang_libelle = rang_eleve(eleve_id, classe.id, trimestre_id)
    resultats = resultats_classe(classe.id, trimestre_id)

    sanctions = sanctions_et_distinctions(moyenne_trim, conduite)

    donnees = dict(
        annee_scolaire=trimestre.annee_scolaire,
        trimestre_libelle=f"{'Premier' if trimestre.numero == 1 else 'Deuxieme' if trimestre.numero == 2 else 'Troisieme'} Trimestre",
        trimestre_numero=trimestre.numero,
        trimestre_numero_lettre=f"{trimestre.numero}e",

        etablissement_nom=etablissement.nom if etablissement else "",
        etablissement_email=etablissement.email if etablissement else "",
        code_creation=etablissement.code_creation if etablissement else "",
        statut=etablissement.statut if etablissement else "",
        logo_url=etablissement.logo_path if etablissement else "",
        photo_url=eleve.photo_path,

        eleve_nom_prenoms=eleve.nom_complet(),
        eleve_sexe=eleve.sexe,
        classe=classe.nom,
        matricule=eleve.matricule,
        date_naissance=eleve.date_naissance,
        lieu_naissance=eleve.lieu_naissance,
        effectif_classe=classe.effectif,

        bilan_lettres=bilan_lettres,
        bilan_sciences=bilan_sciences,
        autres=autres,
        total_coef=total_coef,
        total_moy_coef=round(total_pondere, 2),

        total_heures_absences=absences["total"],
        heures_justifiees=absences["justifiees"],
        heures_non_justifiees=absences["non_justifiees"],
        moyenne_trimestrielle=moyenne_trim,
        rang_trimestre=rang_libelle,
        moy_generale_classe=resultats["moyenne_generale"],
        moy_mini_classe=resultats["moyenne_min"],
        moy_maxi_classe=resultats["moyenne_max"],

        mention_conseil="",
        appreciation_conseil="",
        felicitations=False,
        encouragements=False,
        tableau_honneur=False,
        refuse=False,
        avert_travail=sanctions["avertissement_travail"],
        avert_conduite=sanctions["avertissement_conduite"],
        blame_travail=sanctions["blame_travail"],
        blame_conduite=sanctions["blame_conduite"],
        prof_principal="",
    )

    if trimestre.numero == 3:
        moys = moyennes_des_trois_trimestres(eleve_id, classe.id, trimestre.annee_scolaire)
        moy_annuelle = moyenne_annuelle(eleve_id, classe.id, moys[1], moys[2], moys[3])
        _, rang_annuel_libelle = rang_annuel_eleve(eleve_id, classe.id, trimestre.annee_scolaire)
        donnees.update(
            moy_t1=moys[1], moy_t2=moys[2],
            moy_generale_annuelle=moy_annuelle,
            rang_annuel=rang_annuel_libelle,
            # La décision de fin d'année relève du conseil de classe :
            # à saisir manuellement par l'administration, pas de calcul auto.
            decision_fin_annee="",
        )

    return donnees


@bp.route("/<int:eleve_id>/<int:trimestre_id>")
@login_required
def previsualiser(eleve_id, trimestre_id):
    """
    Écran de prévisualisation obligatoire (section 6.1) : construit toutes
    les données du bulletin puis les envoie au template bulletin.html.
    Accessible à l'admin et au professeur (lecture seule côté professeur) ;
    le contrôle d'accès fin est fait au niveau des liens qui pointent ici.
    Bloqué si l'élève n'est pas à jour de paiement pour ce trimestre.
    """
    eleve = Eleve.query.get_or_404(eleve_id)
    trimestre = Trimestre.query.get_or_404(trimestre_id)

    if not _acces_bulletin_autorise(eleve.classe_id):
        abort(403)

    droit = verifier_droit_bulletin(eleve_id, trimestre.numero, trimestre.annee_scolaire)
    forcer = request.args.get("forcer") == "1" and session.get("role") == "admin"

    if not droit["autorise"] and not forcer:
        return render_template(
            "bulletin_bloque.html", eleve=eleve, trimestre=trimestre, droit=droit,
        )

    if not droit["autorise"] and forcer:
        db.session.add(AuditLog(
            table_cible="bulletin_derogation", enregistrement_id=eleve.id,
            champ="impression_forcee",
            ancienne_valeur=f"reste {droit['montant_manquant']} FCFA",
            nouvelle_valeur=f"T{trimestre.numero} imprimé malgré tout",
            auteur_id=session.get("user_id"),
        ))
        db.session.commit()
        flash(
            f"Bulletin imprimé en dérogation malgré {droit['montant_manquant']} FCFA restant dus.",
            "warning",
        )

    donnees = construire_donnees_bulletin(eleve_id, trimestre_id)
    if donnees is None:
        abort(404)
    return render_template("bulletin.html", **donnees)


@bp.route("/lot/<int:classe_id>/<int:trimestre_id>")
@login_required
def imprimer_lot(classe_id, trimestre_id):
    """
    Génère en un seul document tous les bulletins d'une classe pour un
    trimestre donné (un élève après l'autre, saut de page entre chacun),
    pour une impression ou un export PDF « par lot ». Les élèves qui ne
    sont pas à jour de paiement sont automatiquement écartés du lot et
    listés à part.
    """
    classe = Classe.query.get_or_404(classe_id)
    trimestre = Trimestre.query.get_or_404(trimestre_id)

    if not _acces_bulletin_autorise(classe.id):
        abort(403)

    eleves = sorted(classe.eleves, key=lambda e: (e.nom, e.prenoms))

    fragments = []
    eleves_bloques = []
    for eleve in eleves:
        droit = verifier_droit_bulletin(eleve.id, trimestre.numero, trimestre.annee_scolaire)
        if not droit["autorise"]:
            eleves_bloques.append({"eleve": eleve, "montant_manquant": droit["montant_manquant"]})
            continue
        donnees = construire_donnees_bulletin(eleve.id, trimestre_id)
        if donnees:
            fragments.append(render_template("_bulletin_page.html", **donnees))

    return render_template(
        "bulletin_lot.html", classe=classe, trimestre=trimestre, fragments=fragments,
        eleves_bloques=eleves_bloques,
    )
