"""
Ajoute la gestion de la désactivation de compte (section 29-30 du cahier
des charges) sur une base PostgreSQL EXISTANTE, sans rien supprimer ni
modifier des comptes déjà créés.

Ajoute à la table utilisateur la colonne `actif` (BOOLEAN NOT NULL
DEFAULT TRUE) : tous les comptes existants démarrent "actifs", donc
rien ne change pour les utilisateurs déjà en place. Rejouable sans
risque si le script est relancé.

Utilisation : python migrer_actif_utilisateur.py
"""
from sqlalchemy import text
from app import create_app
from app.models import db

app = create_app()


def colonne_existe(connexion, table, colonne):
    return connexion.execute(text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = :table AND column_name = :colonne"
    ), {"table": table, "colonne": colonne}).first() is not None


with app.app_context():
    with db.engine.connect() as connexion:
        if not colonne_existe(connexion, "utilisateur", "actif"):
            print("utilisateur : ajout de la colonne actif...")
            connexion.execute(text("ALTER TABLE utilisateur ADD COLUMN actif BOOLEAN NOT NULL DEFAULT TRUE"))
        connexion.commit()

    print("Migration terminée. Tous les comptes existants restent actifs, rien n'a été désactivé.")
