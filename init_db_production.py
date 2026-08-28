"""
Initialise une base de données VIDE, prête pour la mise en service réelle :
aucun professeur, classe, matière ou élève de démonstration — juste le
compte administrateur, une fiche établissement à compléter, et les 7
niveaux pédagogiques canoniques (6e à Terminale) nécessaires pour pouvoir
créer une classe (sans eux, le menu déroulant "Niveau" de la page Classes
serait vide).

⚠️ CE SCRIPT EFFACE TOUTE LA BASE avant de la recréer vide — il est fait
pour un TOUT PREMIER déploiement, jamais pour un déploiement déjà en
service. Par sécurité, il refuse de s'exécuter si la base contient déjà
des données (classes, élèves, ou comptes autres que l'admin par défaut) :
relance-le avec --forcer si tu es sûr de vouloir tout effacer.

Utilisation : python init_db_production.py

(Pour tester rapidement avec des données d'exemple, utilise plutôt
init_db.py.)
"""
import secrets
import sys
from app import create_app
from app.models import db, Etablissement, Utilisateur, Classe, Eleve
from app.utils import creer_niveaux_canoniques

app = create_app()

with app.app_context():
    db.create_all()  # ne supprime jamais rien — crée seulement les tables manquantes

    a_des_donnees = (
        Classe.query.first() is not None
        or Eleve.query.first() is not None
        or Utilisateur.query.filter(Utilisateur.identifiant != "admin").first() is not None
    )
    if a_des_donnees and "--forcer" not in sys.argv:
        print("⚠️  Cette base contient déjà des données (classes, élèves ou comptes).")
        print("Ce script EFFACE TOUT avant de recréer une base vide — il n'a été lancé "
              "qu'une fois, au tout premier déploiement, jamais après.")
        print("Pour ajouter les niveaux pédagogiques manquants sans rien effacer, utilise "
              "plutôt : python ajouter_niveaux.py")
        print("Si tu veux vraiment repartir de zéro et perdre ces données, relance avec :")
        print("    python init_db_production.py --forcer")
        sys.exit(1)

    #db.drop_all()
    db.create_all()

    db.session.add(Etablissement(
        nom="", code_creation="", statut="", drena="", annee_scolaire="", email="",
    ))

    # Mot de passe généré aléatoirement à chaque exécution (jamais une
    # valeur fixe comme "admin123") : un mot de passe par défaut connu de
    # tous serait une porte d'entrée triviale pour quiconque connaît ce
    # script (accessible publiquement si le dépôt du projet l'est) et
    # devine que l'établissement ne l'a pas changé. secrets.token_urlsafe
    # est cryptographiquement sûr, contrairement à random/uuid4.
    mot_de_passe_genere = secrets.token_urlsafe(12)

    admin = Utilisateur(identifiant="admin", role="admin")
    admin.set_password(mot_de_passe_genere)
    db.session.add(admin)

    db.session.commit()

    creer_niveaux_canoniques()

    print("Base vide initialisée avec succès.")
    print(f"Connexion admin -> identifiant: admin / mot de passe: {mot_de_passe_genere}")
    print("⚠️  Ce mot de passe n'est affiché qu'ICI, une seule fois : note-le tout de "
          "suite en lieu sûr. Change-le dès la première connexion depuis la page "
          "'Mon compte' de l'espace administrateur.")
    print("Pense à compléter la page 'Établissement' avant de créer tes classes, "
          "matières, professeurs et élèves.")
