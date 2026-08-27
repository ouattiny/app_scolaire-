"""
Authentification de l'API mobile (VIEW) par jetons opaques stockés en
base — et non par JWT auto-suffisant — pour rester fidèle au principe
central du cahier des charges : le serveur reste la SEULE source
d'autorité, y compris pour révoquer une connexion à tout moment (compte
désactivé, déconnexion, changement de mot de passe...). Un JWT signé
resterait valide jusqu'à expiration même après révocation côté serveur ;
un jeton opaque, vérifié en base à chaque requête, ne l'est pas.

Chaque connexion mobile crée une PAIRE de jetons partageant le même
`groupe_session` (uuid) :
- un jeton d'ACCÈS, courte durée de vie (8h, comme la session web de
  l'application ADMIN), à présenter dans l'en-tête HTTP
  `Authorization: Bearer <jeton>` de chaque requête protégée ;
- un jeton de RAFRAÎCHISSEMENT, longue durée (60 jours), utilisé
  uniquement pour obtenir un nouveau jeton d'accès sans redemander le
  mot de passe (utile pour un professeur qui garde l'application
  installée sur son téléphone plusieurs semaines).

Seul le hash SHA-256 du jeton est stocké en base (jamais le jeton en
clair) : une fuite de la base ne permet pas de rejouer les jetons
existants, exactement comme pour les mots de passe.
"""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from functools import wraps

from flask import request, g, jsonify

from .models import db, ApiToken, Utilisateur

DUREE_ACCES = timedelta(hours=8)
DUREE_RAFRAICHISSEMENT = timedelta(days=60)


def _hash_jeton(jeton_clair):
    return hashlib.sha256(jeton_clair.encode("utf-8")).hexdigest()


def _generer_jeton_clair():
    # 48 octets aléatoires (secrets, cryptographiquement sûr) encodés en
    # base64 url-safe : impossible à deviner par force brute.
    return secrets.token_urlsafe(48)


def emettre_paire_jetons(utilisateur, appareil=None, ip=None, groupe_session=None):
    """
    Crée un jeton d'accès + un jeton de rafraîchissement liés par le même
    groupe_session (nouveau uuid si non fourni ; réutilisé lors d'une
    rotation de rafraîchissement pour garder la paire regroupable et
    révocable ensemble).

    Renvoie (jeton_acces_clair, jeton_rafraichissement_clair,
    expire_dans_secondes, groupe_session).
    """
    groupe_session = groupe_session or str(uuid.uuid4())
    maintenant = datetime.utcnow()

    acces_clair = _generer_jeton_clair()
    db.session.add(ApiToken(
        utilisateur_id=utilisateur.id, type="acces", token_hash=_hash_jeton(acces_clair),
        groupe_session=groupe_session, appareil=appareil, ip_creation=ip,
        cree_le=maintenant, expire_le=maintenant + DUREE_ACCES,
    ))

    rafraichissement_clair = _generer_jeton_clair()
    db.session.add(ApiToken(
        utilisateur_id=utilisateur.id, type="rafraichissement", token_hash=_hash_jeton(rafraichissement_clair),
        groupe_session=groupe_session, appareil=appareil, ip_creation=ip,
        cree_le=maintenant, expire_le=maintenant + DUREE_RAFRAICHISSEMENT,
    ))
    db.session.commit()
    return acces_clair, rafraichissement_clair, int(DUREE_ACCES.total_seconds()), groupe_session


def verifier_jeton(jeton_clair, type_attendu):
    """
    Renvoie l'ApiToken correspondant s'il est valide (existe, bon type,
    non révoqué, non expiré), sinon None. Met aussi à jour
    `dernier_usage` pour les jetons d'accès (utile pour "consulter le
    dernier accès" depuis ADMIN, section 29 du cahier des charges).
    """
    if not jeton_clair:
        return None
    jeton = ApiToken.query.filter_by(token_hash=_hash_jeton(jeton_clair), type=type_attendu).first()
    if not jeton or jeton.revoque_le is not None:
        return None
    if jeton.expire_le < datetime.utcnow():
        return None
    if type_attendu == "acces":
        jeton.dernier_usage = datetime.utcnow()
        db.session.commit()
    return jeton


def revoquer_groupe_session(groupe_session):
    """Révoque ensemble les deux jetons (accès + rafraîchissement) d'une même connexion mobile."""
    ApiToken.query.filter_by(groupe_session=groupe_session, revoque_le=None).update(
        {"revoque_le": datetime.utcnow()}, synchronize_session=False,
    )
    db.session.commit()


def revoquer_tous_les_jetons(utilisateur):
    """
    Révoque IMMÉDIATEMENT toutes les sessions mobiles actives d'un
    utilisateur, tous appareils confondus — nécessaire quand un compte
    est désactivé depuis ADMIN (section 30) : il ne doit plus pouvoir
    envoyer de nouvelles données au serveur, même s'il possède encore un
    jeton d'accès non expiré sur son téléphone. Pas encore appelée
    depuis l'interface ADMIN (chantier suivant : gestion des comptes
    mobiles) — la fonction est prête pour cette intégration.
    """
    ApiToken.query.filter_by(utilisateur_id=utilisateur.id, revoque_le=None).update(
        {"revoque_le": datetime.utcnow()}, synchronize_session=False,
    )
    db.session.commit()


def _erreur_json(message, code):
    return jsonify({"erreur": message}), code


def jeton_requis(vue):
    """
    Décorateur pour les routes API protégées : exige un jeton d'accès
    valide dans l'en-tête `Authorization: Bearer <jeton>`. Place
    l'utilisateur et le jeton courants dans flask.g pour la vue et pour
    les décorateurs combinés (voir role_requis ci-dessous).
    """
    @wraps(vue)
    def enveloppe(*args, **kwargs):
        entete = request.headers.get("Authorization", "")
        if not entete.startswith("Bearer "):
            return _erreur_json("Authentification requise.", 401)
        jeton_clair = entete[len("Bearer "):].strip()
        jeton = verifier_jeton(jeton_clair, "acces")
        if not jeton:
            return _erreur_json("Jeton invalide ou expiré.", 401)
        utilisateur = db.session.get(Utilisateur, jeton.utilisateur_id)
        if not utilisateur:
            return _erreur_json("Jeton invalide ou expiré.", 401)
        if not utilisateur.actif:
            # Filet de sécurité : la désactivation d'un compte révoque déjà
            # tous ses jetons (voir revoquer_tous_les_jetons), donc ce cas
            # ne devrait normalement jamais se présenter — mais on ne fait
            # jamais reposer une vérification de permission sur un seul
            # mécanisme si un second contrôle direct est aussi simple.
            return _erreur_json("Ce compte a été désactivé.", 403)
        g.api_utilisateur = utilisateur
        g.api_token = jeton
        return vue(*args, **kwargs)
    return enveloppe


def role_requis(*roles_autorises):
    """
    À empiler avec @jeton_requis (au-dessus, dans l'ordre des
    décorateurs — voir routes_api.py). Le contrôle est fait CÔTÉ SERVEUR
    à chaque requête : ce n'est jamais l'application mobile qui décide
    d'afficher ou de cacher une fonctionnalité selon le rôle.
    """
    def decorateur(vue):
        @wraps(vue)
        def enveloppe(*args, **kwargs):
            if getattr(g, "api_utilisateur", None) is None:
                return _erreur_json("Authentification requise.", 401)
            if g.api_utilisateur.role not in roles_autorises:
                return _erreur_json("Accès non autorisé pour ce rôle.", 403)
            return vue(*args, **kwargs)
        return enveloppe
    return decorateur
