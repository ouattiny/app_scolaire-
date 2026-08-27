"""
Moteur de calcul de la scolarité — échéancier flexible (3 tranches, 4
tranches, ou plus, au choix de l'administration) et vérification du
droit à l'impression du bulletin, trimestre par trimestre.
"""
import re
from .models import db, Eleve, FraisScolarite, EcheancierTranche, Paiement, CompteurRecu
from .utils import classes_ordonnees


def generer_numero_recu():
    """
    Génère un numéro de reçu unique, attribué automatiquement par
    l'application (ex: REC-000001, REC-000002...), sans limite de volume
    et sans risque de doublon même si plusieurs utilisateurs enregistrent
    un paiement au même moment.

    Fonctionnement : une ligne unique (CompteurRecu) est verrouillée avec
    SELECT ... FOR UPDATE avant d'être incrémentée. Si deux requêtes
    arrivent en même temps, PostgreSQL fait patienter la seconde jusqu'à
    ce que la première ait validé (COMMIT) son incrément — il ne peut
    donc jamais y avoir deux paiements avec le même numéro. C'est aussi
    beaucoup plus rapide que l'ancienne méthode (qui relisait TOUS les
    paiements existants à chaque reçu généré) : ici, une seule ligne est
    lue et mise à jour, quel que soit le nombre de reçus déjà émis.

    IMPORTANT : cette fonction doit être appelée à l'intérieur de la même
    transaction que l'ajout du Paiement (avant le db.session.commit() qui
    enregistre le paiement), afin que le verrou couvre les deux écritures.
    """
    compteur = db.session.execute(
        db.select(CompteurRecu).with_for_update()
    ).scalar_one_or_none()

    if compteur is None:
        # Première utilisation : on initialise à partir du plus grand
        # numéro déjà présent (upgrade d'une base existante), sinon 0.
        plus_grand = 0
        for p in Paiement.query.all():
            trouve = re.match(r"REC-(\d+)$", p.numero_recu or "")
            if trouve:
                plus_grand = max(plus_grand, int(trouve.group(1)))
        compteur = CompteurRecu(dernier_numero=plus_grand)
        db.session.add(compteur)
        db.session.flush()

    compteur.dernier_numero += 1
    return f"REC-{compteur.dernier_numero:06d}"


def frais_scolarite_de_l_eleve(eleve_id, annee_scolaire=None):
    """
    Retrouve la fiche de frais de scolarité applicable à un élève,
    d'après sa classe (et l'année scolaire si précisée, sinon la plus
    récente enregistrée pour cette classe).
    """
    eleve = Eleve.query.get(eleve_id)
    if not eleve:
        return None
    requete = FraisScolarite.query.filter_by(classe_id=eleve.classe_id)
    if annee_scolaire:
        requete = requete.filter_by(annee_scolaire=annee_scolaire)
    return requete.order_by(FraisScolarite.annee_scolaire.desc()).first()


def total_paye(eleve_id):
    """Somme de tous les versements enregistrés pour un élève."""
    paiements = Paiement.query.filter_by(eleve_id=eleve_id).all()
    return round(sum(p.montant for p in paiements), 2)


def cumul_exige(frais, trimestre_numero):
    """
    Somme des tranches exigibles au plus tard à ce trimestre (toutes les
    tranches dont le trimestre associé est <= trimestre_numero).
    """
    if not frais:
        return 0.0
    return round(sum(
        t.montant_exige for t in frais.tranches if t.trimestre_associe <= trimestre_numero
    ), 2)


def verifier_droit_bulletin(eleve_id, trimestre_numero, annee_scolaire=None):
    """
    Vérifie si un élève est à jour de paiement pour retirer son bulletin
    d'un trimestre donné.

    Retourne un dict :
        {
            "autorise": bool,
            "total_paye": float,
            "cumul_exige": float,
            "montant_manquant": float,
            "frais": FraisScolarite ou None,
        }

    Si aucun frais de scolarité n'est configuré pour la classe de
    l'élève, l'impression n'est PAS bloquée (rien à vérifier) — il faut
    que l'administration configure explicitement un échéancier pour que
    le blocage s'applique.
    """
    frais = frais_scolarite_de_l_eleve(eleve_id, annee_scolaire)
    if not frais or not frais.tranches:
        return {
            "autorise": True, "total_paye": total_paye(eleve_id),
            "cumul_exige": 0.0, "montant_manquant": 0.0, "frais": frais,
        }

    paye = total_paye(eleve_id)
    exige = cumul_exige(frais, trimestre_numero)
    manquant = round(max(0.0, exige - paye), 2)

    return {
        "autorise": paye >= exige,
        "total_paye": paye,
        "cumul_exige": exige,
        "montant_manquant": manquant,
        "frais": frais,
    }


def statut_tranches(eleve_id, frais):
    """
    Pour l'affichage sur la fiche élève : statut de chaque tranche de
    l'échéancier (Payée / Partiellement payée / Non payée), en imputant
    le total versé aux tranches dans l'ordre chronologique.
    """
    if not frais:
        return []
    paye_restant = total_paye(eleve_id)
    resultats = []
    for tranche in frais.tranches:
        if paye_restant >= tranche.montant_exige:
            statut = "Payée"
            verse_sur_tranche = tranche.montant_exige
        elif paye_restant > 0:
            statut = "Partiellement payée"
            verse_sur_tranche = paye_restant
        else:
            statut = "Non payée"
            verse_sur_tranche = 0.0
        paye_restant = max(0.0, paye_restant - tranche.montant_exige)
        resultats.append({
            "tranche": tranche,
            "statut": statut,
            "verse": round(verse_sur_tranche, 2),
            "reste": round(tranche.montant_exige - verse_sur_tranche, 2),
        })
    return resultats


def trimestres_autorises(eleve_id, annee_scolaire=None):
    """Liste des numéros de trimestre (1, 2, 3) pour lesquels l'élève est à jour."""
    return [n for n in (1, 2, 3) if verifier_droit_bulletin(eleve_id, n, annee_scolaire)["autorise"]]


def statistiques_scolarite(annee_scolaire=None):
    """
    Montant total dû, payé et restant, par classe et pour toutes les
    classes combinées. Le montant dû d'une classe = son montant total de
    scolarité (le plus récent si l'année n'est pas précisée) × son effectif.

    Fait un seul aller-retour base de données pour la somme des
    paiements de TOUTES les classes (regroupée par classe), plutôt qu'une
    requête par élève de chaque classe — indispensable pour rester rapide
    avec beaucoup de classes et beaucoup d'élèves (sans ça : 80 classes ×
    60 élèves = 4 800 requêtes rien que pour cette page).
    """
    classes = classes_ordonnees()
    classe_ids = [c.id for c in classes]

    paye_par_classe = dict(
        db.session.query(Eleve.classe_id, db.func.coalesce(db.func.sum(Paiement.montant), 0.0))
        .join(Paiement, Paiement.eleve_id == Eleve.id)
        .filter(Eleve.classe_id.in_(classe_ids))
        .group_by(Eleve.classe_id)
        .all()
    ) if classe_ids else {}

    par_classe = []
    total_du_ecole, total_paye_ecole = 0.0, 0.0

    for classe in classes:
        requete = FraisScolarite.query.filter_by(classe_id=classe.id)
        if annee_scolaire:
            requete = requete.filter_by(annee_scolaire=annee_scolaire)
        frais = requete.order_by(FraisScolarite.annee_scolaire.desc()).first()

        effectif = len(classe.eleves)
        montant_du = (frais.montant_total * effectif) if frais else 0.0
        montant_paye = round(paye_par_classe.get(classe.id, 0.0), 2)
        montant_reste = round(max(0.0, montant_du - montant_paye), 2)

        par_classe.append({
            "classe": classe, "effectif": effectif, "frais_configures": frais is not None,
            "montant_du": round(montant_du, 2), "montant_paye": montant_paye,
            "montant_reste": montant_reste,
        })
        total_du_ecole += montant_du
        total_paye_ecole += montant_paye

    return {
        "par_classe": par_classe,
        "total_du": round(total_du_ecole, 2),
        "total_paye": round(total_paye_ecole, 2),
        "total_reste": round(max(0.0, total_du_ecole - total_paye_ecole), 2),
    }
