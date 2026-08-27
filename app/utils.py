"""
Petites fonctions utilitaires partagées entre plusieurs modules de
routes, pour éviter de dupliquer une même logique un peu partout.
"""
import re
from .models import Classe, Eleve, Professeur, Matiere, Trimestre, Niveau, db
from .annee import annee_active_id

LONGUEUR_MIN_MOT_DE_PASSE = 8


def mot_de_passe_trop_faible(mot_de_passe):
    """
    Renvoie un message d'erreur si le mot de passe ne respecte pas
    l'exigence minimale (longueur >= 8), sinon None. Vérification
    TOUJOURS faite côté serveur (jamais seulement via l'attribut
    HTML minlength d'un champ, qu'une requête directe contournerait
    facilement) — appelée depuis chaque route qui crée ou réinitialise
    un mot de passe (professeur, direction, compte admin).
    """
    if not mot_de_passe or len(mot_de_passe) < LONGUEUR_MIN_MOT_DE_PASSE:
        return f"Le mot de passe doit contenir au moins {LONGUEUR_MIN_MOT_DE_PASSE} caractères."
    return None


def _cle_tri_niveau(classe):
    """
    Trie les classes du niveau le plus élevé au plus bas (6e, 5e, 4e, 3e...)
    en repérant le numéro dans le nom du niveau (ex: "6e" -> 6), puis par
    nom de classe à l'intérieur d'un même niveau (3eme A, 3eme B...).
    Les niveaux sans numéro détecté sont relégués à la fin, sans planter.
    """
    numero = 0
    if classe.niveau and classe.niveau.nom:
        trouve = re.search(r"\d+", classe.niveau.nom)
        if trouve:
            numero = int(trouve.group())
    return (-numero, classe.nom)


def classes_ordonnees():
    """
    Toutes les classes DE L'ANNÉE SCOLAIRE ACTIVE, triées pédagogiquement
    (6e -> 3e), prêtes à afficher. Ne renvoie jamais les classes d'une
    année archivée (voir les écrans Archives pour celles-ci) : c'est ce
    qui garantit qu'aucun écran opérationnel ne mélange deux années.
    """
    classes = Classe.query.filter_by(annee_scolaire_id=annee_active_id()).all()
    return sorted(classes, key=_cle_tri_niveau)


def classes_pour_annee(annee_scolaire_id):
    """
    Comme classes_ordonnees(), mais pour une année scolaire précise
    (active ou archivée) plutôt que l'année active — utilisé par le
    module Archives, qui doit pouvoir figer/consulter une année qui
    n'est plus forcément l'année en cours.
    """
    classes = Classe.query.filter_by(annee_scolaire_id=annee_scolaire_id).all()
    return sorted(classes, key=_cle_tri_niveau)


def eleves_annee_active():
    """Requête de base (non exécutée) des élèves de l'année active — à
    affiner avec d'autres .filter_by()/.filter() avant .all()."""
    return Eleve.query.filter_by(annee_scolaire_id=annee_active_id())


def professeurs_annee_active():
    return Professeur.query.filter_by(annee_scolaire_id=annee_active_id()).order_by(Professeur.nom).all()


def matieres_annee_active():
    return Matiere.query.filter_by(annee_scolaire_id=annee_active_id()).all()


def trimestres_annee_active():
    """Les trimestres de l'année active, les plus récents d'abord — même
    tri que l'ancien `Trimestre.query.order_by(Trimestre.annee_scolaire.desc(), Trimestre.numero)`
    partout ailleurs dans l'appli, mais désormais limité à l'année en cours."""
    return (
        Trimestre.query.filter_by(annee_scolaire_id=annee_active_id())
        .order_by(Trimestre.numero)
        .all()
    )


def appartient_a_annee_active(objet):
    """
    Vérifie qu'un enregistrement déjà récupéré par son id (Eleve, Classe,
    Professeur, Matiere, Trimestre) appartient bien à l'année scolaire
    active, pour empêcher qu'un lien ou favori pointant vers un ancien id
    ne permette de modifier une donnée archivée depuis un écran de
    saisie courant. Renvoie True si l'objet n'a pas de notion d'année
    (rien à vérifier) ou s'il appartient à l'année active.
    """
    annee_id = getattr(objet, "annee_scolaire_id", None)
    return annee_id is None or annee_id == annee_active_id()


# ---------------------------------------------------------------------------
# Niveaux canoniques (premier cycle + second cycle) — liste de référence
# unique utilisée à la fois pour peupler la base (installation/migration)
# et pour construire les menus déroulants "Niveau" dans l'interface, afin
# qu'il n'existe qu'un seul endroit où ces 7 niveaux sont définis.
# La 2nde appartient TOUJOURS au second cycle, jamais au premier.
# ---------------------------------------------------------------------------
NIVEAUX_CANONIQUES = [
    ("6e", "premier_cycle"), ("5e", "premier_cycle"), ("4e", "premier_cycle"), ("3e", "premier_cycle"),
    ("2nde", "second_cycle"), ("1ère", "second_cycle"), ("Terminale", "second_cycle"),
]


def niveaux_ordonnes():
    """Tous les Niveau existants, dans l'ordre pédagogique canonique
    (premier cycle du 6e au 3e, puis second cycle du 2nde à la Terminale),
    pour peupler les menus déroulants "Niveau" de façon cohérente."""
    ordre = {nom: i for i, (nom, _cycle) in enumerate(NIVEAUX_CANONIQUES)}
    return sorted(Niveau.query.all(), key=lambda n: ordre.get(n.nom, len(ordre)))


def creer_niveaux_canoniques():
    """
    Crée les 7 niveaux canoniques (premier cycle + second cycle) s'ils
    n'existent pas déjà, sans jamais toucher à un niveau existant (pas de
    doublon si un niveau du même nom existe déjà, quel que soit son cycle
    actuel). Idempotent : peut être appelé à chaque démarrage sans risque.
    """
    for nom, cycle in NIVEAUX_CANONIQUES:
        if not Niveau.query.filter_by(nom=nom).first():
            db.session.add(Niveau(nom=nom, cycle=cycle))
    db.session.commit()
