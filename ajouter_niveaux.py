"""
Corrige un déploiement déjà en place où le menu "Niveau" (page Classes)
apparaît vide : `init_db_production.py` ne créait pas encore les 7
niveaux pédagogiques canoniques (6e à Terminale) — corrigé depuis, mais
ne s'applique pas rétroactivement à une base déjà initialisée avant ce
correctif.

Ce script n'ajoute QUE les niveaux manquants — il ne touche à AUCUNE
autre donnée (établissement, comptes, classes déjà créées...). Rejouable
sans risque si relancé.

Utilisation (dans la console Bash PythonAnywhere, environnement virtuel
activé) : python ajouter_niveaux.py
"""
from app import create_app
from app.models import db
from app.utils import creer_niveaux_canoniques, niveaux_ordonnes

app = create_app()

with app.app_context():
    avant = len(niveaux_ordonnes())
    creer_niveaux_canoniques()
    apres = len(niveaux_ordonnes())
    if apres > avant:
        print(f"{apres - avant} niveau(x) ajouté(s). Recharge la page Classes.")
    else:
        print("Rien à ajouter, les niveaux existaient déjà — le problème vient d'ailleurs.")
