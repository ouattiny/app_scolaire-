"""
Extensions Flask instanciées ici (sans l'application) puis attachées à
l'app dans create_app() via .init_app(app) — permet de les importer
depuis les modules de routes sans dépendance circulaire.
"""
from flask import session
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf import CSRFProtect


def cle_limitation():
    """
    Clé utilisée par Flask-Limiter pour compter les requêtes : une fois
    connecté, on limite PAR UTILISATEUR (session["user_id"]) plutôt que
    par adresse IP. C'est important pour une école : tout le personnel
    d'un même établissement partage souvent la même adresse IP publique
    (une seule connexion Internet/box pour tout le bâtiment) — limiter
    par IP reviendrait à faire partager le même quota de requêtes à 50
    utilisateurs différents, ce qui bloquerait toute l'école en quelques
    minutes d'usage normal. Avant connexion (page de login elle-même),
    on retombe sur l'adresse IP, qui reste la bonne protection
    anti-bruteforce pour des tentatives de connexion.
    """
    if "user_id" in session:
        return f"utilisateur:{session['user_id']}"
    return get_remote_address()


# Anti-bruteforce : limites globales par défaut, resserrées sur la
# route de connexion via un décorateur dédié dans routes_auth.py.
# Les limites ci-dessous sont volontairement larges (elles ne servent
# qu'à absorber un usage anormal/un bug côté client qui spammerait des
# requêtes) : avec des limites basses, un seul utilisateur actif
# (navigation + saisie de notes + impressions) peut légitimement
# dépasser plusieurs dizaines de requêtes en quelques minutes.
# storage_uri="memory://" : stockage en mémoire du process, adapté à un
# déploiement mono-processus (le cas ici) — supprime l'avertissement de
# Flask-Limiter qui suggère un stockage externe (Redis) pour du
# multi-processus/multi-serveur, hors de portée de ce projet.
limiter = Limiter(
    key_func=cle_limitation,
    default_limits=["20000 per day", "3000 per hour"],
    storage_uri="memory://",
)

# Protection CSRF sur tous les formulaires POST de l'application.
csrf = CSRFProtect()
