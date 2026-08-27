"""
Application mobile VIEW — servie comme PWA installable.

Ce blueprint ne fait QUE servir la coquille (shell) HTML/CSS/JS et le
manifeste : toute la logique métier (connexion, notes, pointage...)
passe exclusivement par l'API JSON de app/routes_api.py, jamais par ce
blueprint. Le shell est une seule page ; la navigation entre écrans
(Accueil, Mes classes, Saisie des notes, Pointage, Profil) se fait
côté client en JavaScript (voir app/static/view/app.js), pas par des
routes Flask différentes — nécessaire pour qu'une PWA installée
fonctionne comme une vraie application (pas de rechargement de page
entre écrans).
"""
from flask import Blueprint, render_template, jsonify, current_app, send_from_directory

from .models import Etablissement

bp = Blueprint("view", __name__, url_prefix="/view")


@bp.route("/")
def shell():
    etablissement = Etablissement.query.first()
    return render_template("view_shell.html", etablissement_app=etablissement)


@bp.route("/manifest.webmanifest")
def manifest():
    """
    Manifeste généré dynamiquement à partir de la configuration de
    l'établissement (section 7 du cahier des charges : ne jamais coder
    en dur le nom de l'école dans un composant). Les icônes restent des
    fichiers statiques communs à tous les déploiements — lors de la
    duplication du projet pour un nouvel établissement, les remplacer
    dans app/static/view/icons/ fait partie de la même étape que la
    configuration du logo (section 2).
    """
    etablissement = Etablissement.query.first()
    nom = etablissement.nom if etablissement and etablissement.nom else "Gestion Scolaire"
    return jsonify({
        "name": f"{nom} — Gestion Scolaire VIEW",
        "short_name": "Scolaire VIEW",
        "description": "Application mobile pour les professeurs et la direction : saisie des notes et pointage, connectées en direct au serveur de l'établissement.",
        "start_url": "/view/",
        "scope": "/view/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#0B5F39",
        "theme_color": "#0E7C4A",
        "lang": "fr",
        "icons": [
            {"src": "/static/view/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/view/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/view/icons/icon-maskable-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
            {"src": "/static/view/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    })


@bp.route("/service-worker.js")
def service_worker():
    """
    Servi à la racine de /view/ (et non depuis /static/) : le champ
    `scope` du manifeste est /view/, et un service worker ne peut
    contrôler que les URLs sous le chemin depuis lequel il est servi.
    Le fichier lui-même vit dans app/static/view/ comme les autres
    assets ; cette route se contente de le republier à la bonne URL.
    """
    return send_from_directory(
        f"{current_app.static_folder}/view", "sw.js", mimetype="application/javascript",
    )
