"""
Point d'entrée WSGI générique — pour PythonAnywhere et tout autre
hébergeur qui s'attend à trouver une variable `application` (norme
WSGI), plutôt que le `app` utilisé par app.py pour le lancement en
réseau local avec Waitress.

Sur PythonAnywhere, ce fichier n'est PAS directement celui que
l'hébergeur exécute (PythonAnywhere gère son propre fichier de
configuration WSGI, à un chemin fixe qu'il crée automatiquement) — voir
DEPLOIEMENT_PYTHONANYWHERE.md pour le contenu exact à coller dans ce
fichier généré. Celui-ci reste utile tel quel pour d'autres hébergeurs
WSGI classiques (ex. `gunicorn wsgi:application`).
"""
from app import create_app

application = create_app()
