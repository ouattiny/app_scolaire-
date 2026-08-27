"""
Crée la table api_token (jetons d'authentification de l'application
mobile VIEW — voir app/api_auth.py) sur une base PostgreSQL EXISTANTE,
sans toucher aux données déjà en place (utilisateurs, élèves, notes...).
Rejouable sans risque si le script est relancé.

Utilisation : python migrer_api_tokens.py
"""
from app import create_app
from app.models import db

app = create_app()

with app.app_context():
    db.create_all()  # crée api_token si elle n'existe pas encore ; ne touche à rien d'autre
    print("Migration terminée : table api_token prête. Aucune donnée existante n'a été modifiée.")
