"""
Authentification simple par session + décorateurs de contrôle des rôles.
Rôles : "admin" (direction/informaticien), "professeur", le portail de
consultation "directeur", "censeur", "chef_etablissement", et
"secretaire" (portail de consultation limité : élèves, professeurs,
vérification de reçus).
"""
from functools import wraps
from flask import session, redirect, url_for, flash, abort


def login_utilisateur(utilisateur):
    session["user_id"] = utilisateur.id
    session["role"] = utilisateur.role
    session["professeur_id"] = utilisateur.professeur_id
    # Session "permanente" : sans ce marqueur, Flask ignore
    # PERMANENT_SESSION_LIFETIME (8h, configuré dans __init__.py) et émet
    # un cookie de session "de navigateur" qui ne périme jamais tant que
    # le navigateur reste ouvert — potentiellement bien plus longtemps
    # que la journée de classe visée. Avec permanent=True, Flask pose une
    # date d'expiration réelle sur le cookie et l'applique côté serveur.
    session.permanent = True


def logout_utilisateur():
    session.clear()


def utilisateur_connecte():
    return "user_id" in session


def _compte_toujours_actif():
    """
    Revérifie en BASE, à chaque requête protégée, que le compte associé
    à la session est toujours actif.

    Sans ce contrôle, désactiver un compte (admin > Professeurs >
    désactiver) ne fait qu'empêcher une FUTURE connexion : une session
    web déjà ouverte au moment de la désactivation continuerait de
    fonctionner normalement jusqu'à l'expiration naturelle du cookie
    (jusqu'à 8h, voir PERMANENT_SESSION_LIFETIME), alors que l'écran
    d'administration annonce une coupure immédiate — c'est déjà le cas
    pour les jetons mobiles (api_auth.revoquer_tous_les_jetons), qui
    doit avoir son équivalent ici pour le web.
    """
    from .models import Utilisateur
    user_id = session.get("user_id")
    if user_id is None:
        return False
    utilisateur = Utilisateur.query.get(user_id)
    if not utilisateur or not utilisateur.actif:
        session.clear()
        return False
    return True


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not utilisateur_connecte() or not _compte_toujours_actif():
            flash("Veuillez vous connecter.", "warning")
            return redirect(url_for("auth.connexion"))
        return view(*args, **kwargs)
    return wrapped


def role_required(role_attendu):
    """Restreint une route à un rôle précis (ex: "admin" ou "professeur")."""
    def decorateur(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not utilisateur_connecte() or not _compte_toujours_actif():
                flash("Veuillez vous connecter.", "warning")
                return redirect(url_for("auth.connexion"))
            if session.get("role") != role_attendu:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorateur


def role_required_any(*roles_attendus):
    """Restreint une route à l'un des rôles listés."""
    def decorateur(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not utilisateur_connecte() or not _compte_toujours_actif():
                flash("Veuillez vous connecter.", "warning")
                return redirect(url_for("auth.connexion"))
            if session.get("role") not in roles_attendus:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorateur
