"""
Verrouillage progressif des tentatives de connexion + journal de
sécurité — entièrement côté serveur (base de données), jamais dans la
session du navigateur ni dans localStorage/sessionStorage/cookies
contrôlables par la personne qui se connecte : un compteur stocké côté
client peut toujours être remis à zéro en vidant les cookies, ce qui
viderait complètement la protection de son sens.

Fonctionne entièrement hors-ligne : aucune dépendance à un service
externe, seule l'horloge du serveur fait foi (datetime.utcnow()).
"""
from datetime import datetime, timedelta
from .models import db, JournalConnexion

SEUIL_TENTATIVES = 5

# Palier 1 -> 15 min, palier 2 -> 30 min, palier 3 -> 1h (plafond : ne
# grimpe jamais plus haut, le blocage reste toujours temporaire).
DUREES_VERROUILLAGE = {1: 15 * 60, 2: 30 * 60, 3: 60 * 60}

MESSAGES_VERROUILLAGE = {
    1: "Trop de tentatives de connexion. Pour votre sécurité, l'accès est "
       "temporairement bloqué. Veuillez réessayer dans {duree}.",
    2: "Nombre excessif de tentatives incorrectes. Votre accès est "
       "temporairement bloqué pendant {duree}.",
    3: "Votre compte est temporairement verrouillé en raison d'un nombre "
       "excessif de tentatives de connexion. Réessayez dans {duree}.",
}


def formater_duree(secondes):
    """secondes -> "14 min 32 s" (ou "1 h 03 min" au-delà d'une heure)."""
    secondes = max(0, int(secondes))
    heures, reste = divmod(secondes, 3600)
    minutes, sec = divmod(reste, 60)
    if heures:
        return f"{heures} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {sec:02d} s"
    return f"{sec} s"


def _journaliser(type_evenement, identifiant_saisi=None, utilisateur=None, ip=None, niveau=None):
    db.session.add(JournalConnexion(
        identifiant_saisi=identifiant_saisi or (utilisateur.identifiant if utilisateur else None),
        utilisateur_id=utilisateur.id if utilisateur else None,
        adresse_ip=ip, type_evenement=type_evenement, niveau_verrouillage=niveau,
    ))


def message_si_verrouille(utilisateur):
    """
    Si le compte est actuellement verrouillé, renvoie le message à
    afficher (avec le temps restant) ; sinon renvoie None. Le serveur
    est la seule autorité : ce message est recalculé à CHAQUE requête à
    partir de l'horloge serveur, jamais d'un compte à rebours côté
    navigateur.
    """
    if not utilisateur or not utilisateur.actuellement_verrouille():
        return None
    niveau = utilisateur.niveau_verrouillage or 1
    duree = formater_duree(utilisateur.secondes_avant_deblocage())
    return MESSAGES_VERROUILLAGE.get(niveau, MESSAGES_VERROUILLAGE[3]).format(duree=duree)


def enregistrer_tentative_echouee(utilisateur, ip=None):
    """
    Incrémente le compteur d'échecs d'UN compte précis (jamais celui
    d'un autre : le verrouillage de l'utilisateur A ne touche jamais
    l'utilisateur B). Au 5e échec consécutif, verrouille le compte pour
    la durée du palier atteint (15 min -> 30 min -> 1h, plafonné).
    """
    utilisateur.tentatives_echouees = (utilisateur.tentatives_echouees or 0) + 1
    utilisateur.derniere_tentative = datetime.utcnow()

    if utilisateur.tentatives_echouees >= SEUIL_TENTATIVES:
        nouveau_niveau = min(3, (utilisateur.niveau_verrouillage or 0) + 1)
        duree_s = DUREES_VERROUILLAGE[nouveau_niveau]
        utilisateur.niveau_verrouillage = nouveau_niveau
        utilisateur.verrouille_depuis = datetime.utcnow()
        utilisateur.verrouille_jusqu_a = datetime.utcnow() + timedelta(seconds=duree_s)
        utilisateur.tentatives_echouees = 0  # le prochain palier recompte 5 échecs frais
        _journaliser("compte_verrouille", utilisateur=utilisateur, ip=ip, niveau=nouveau_niveau)
    else:
        _journaliser("tentative_echouee", utilisateur=utilisateur, ip=ip)

    db.session.commit()


def enregistrer_tentative_identifiant_inconnu(identifiant_saisi, ip=None):
    """
    Identifiant qui ne correspond à aucun compte : rien à verrouiller
    (pas de compte auquel rattacher un compteur), mais l'évènement est
    quand même journalisé — utile pour repérer un balayage
    d'identifiants. La protection contre ce cas précis repose sur la
    limite par adresse IP (Flask-Limiter, indépendante de ce mécanisme).
    """
    _journaliser("tentative_echouee", identifiant_saisi=identifiant_saisi, ip=ip)
    db.session.commit()


def enregistrer_connexion_reussie(utilisateur, ip=None):
    avait_deja_ete_verrouille = bool(utilisateur.niveau_verrouillage)
    utilisateur.tentatives_echouees = 0
    utilisateur.niveau_verrouillage = 0
    utilisateur.verrouille_depuis = None
    utilisateur.verrouille_jusqu_a = None
    utilisateur.derniere_connexion_reussie = datetime.utcnow()
    _journaliser("connexion_reussie", utilisateur=utilisateur, ip=ip)
    if avait_deja_ete_verrouille:
        # Le compte avait déjà connu un cycle de verrouillage : cette
        # connexion réussie efface ce passif — évènement distinct du
        # déblocage manuel par un administrateur (section 16).
        _journaliser("compte_deverrouille", utilisateur=utilisateur, ip=ip)
    db.session.commit()


def deverrouiller_manuellement(utilisateur, ip=None):
    """Déblocage anticipé par un administrateur (section 15)."""
    utilisateur.tentatives_echouees = 0
    utilisateur.niveau_verrouillage = 0
    utilisateur.verrouille_depuis = None
    utilisateur.verrouille_jusqu_a = None
    _journaliser("deverrouillage_administrateur", utilisateur=utilisateur, ip=ip)
    db.session.commit()
