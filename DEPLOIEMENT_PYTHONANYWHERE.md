# Déploiement sur PythonAnywhere (compte gratuit)

Ce guide suppose un **premier déploiement à vide** (pas de données réelles
à transférer) et un **compte PythonAnywhere gratuit**.

⚠️ Contrainte du compte gratuit, vérifiée avant d'écrire ce guide : aucune
connexion sortante vers un serveur de base de données n'est possible (ni
PostgreSQL PythonAnywhere — payant — ni PostgreSQL externe). L'application
utilise donc **SQLite** ici (fichier local, pas de serveur de base de
données à joindre) — voir la note dans `app/__init__.py`. PostgreSQL reste
disponible plus tard en définissant `DATABASE_URL` si tu passes un jour sur
un compte payant.

---

## 1. Déposer le code sur PythonAnywhere

Dans un onglet **Consoles → Bash** de PythonAnywhere :

```bash
git clone <url-de-ton-dépôt> gestion_scolaire
# ou, si tu n'utilises pas Git : dépose le .zip du projet via l'onglet
# "Files", puis dans la console : unzip gestion_scolaire.zip
cd gestion_scolaire
```

## 2. Environnement virtuel et dépendances

```bash
mkvirtualenv --python=/usr/bin/python3.10 venv-scolaire
pip install -r requirements.txt
```
(`mkvirtualenv` active déjà l'environnement — les prochaines connexions,
réactive-le avec `workon venv-scolaire`.)

## 3. Créer la base SQLite et le compte admin

Toujours dans cette console, avec l'environnement virtuel actif :

```bash
python init_db_production.py
```

Ceci crée `instance/gestion_scolaire.db` (base vide, juste le compte
admin — voir la sortie de la commande pour l'identifiant/mot de passe
générés) avec **tout le schéma actuel**, y compris les tables ajoutées
pour l'application mobile (`api_token`, colonne `actif`) — pas besoin de
rejouer les scripts `migrer_*.py` sur un premier déploiement, ils ne
servent qu'à mettre à niveau une base déjà existante.

## 4. Créer l'application web

Onglet **Web → Add a new web app** :
- Choisis **Manual configuration** (pas "Flask" dans l'assistant guidé —
  ce mode générerait sa propre structure, alors qu'on veut pointer vers
  ce projet existant), puis la version Python correspondant à celle de
  l'environnement virtuel créé à l'étape 2.

## 5. Configurer le fichier WSGI

Toujours dans l'onglet Web, section **Code**, clique sur le chemin
affiché à côté de *WSGI configuration file* (PythonAnywhere l'a déjà créé
automatiquement à un chemin fixe). **Remplace tout son contenu** par :

```python
import sys
import os

# Adapte "tonpseudo" à ton nom d'utilisateur PythonAnywhere.
chemin_projet = "/home/tonpseudo/gestion_scolaire"
if chemin_projet not in sys.path:
    sys.path.insert(0, chemin_projet)

# Variables d'environnement — un compte gratuit n'a pas d'onglet dédié
# pour ça, on les définit donc ici, avant l'import de l'application.
os.environ["SECRET_KEY"] = "remplace-par-une-vraie-cle-secrete-longue-et-aleatoire"
os.environ["FORCE_HTTPS"] = "true"  # PythonAnywhere sert toujours en HTTPS

from app import create_app
application = create_app()
```

Génère une vraie valeur pour `SECRET_KEY` (pas besoin de la retenir, juste
qu'elle soit longue et imprévisible) :
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

## 6. Configurer le chemin de l'environnement virtuel

Dans l'onglet Web, section **Virtualenv**, indique :
```
/home/tonpseudo/.virtualenvs/venv-scolaire
```

## 7. Fichiers statiques

Section **Static files** de l'onglet Web, ajoute :

| URL | Directory |
|---|---|
| `/static/` | `/home/tonpseudo/gestion_scolaire/app/static/` |

(Optionnel mais recommandé : PythonAnywhere sert alors ces fichiers
directement, plus vite que de passer par l'application Flask.)

## 8. Recharger et tester

Bouton vert **Reload** en haut de l'onglet Web, puis ouvre
`https://tonpseudo.pythonanywhere.com/connexion` — connecte-toi avec le
compte admin créé à l'étape 3.

Teste aussi l'app mobile : `https://tonpseudo.pythonanywhere.com/view/`
(sur un téléphone, le navigateur devrait proposer "Ajouter à l'écran
d'accueil" / "Installer l'application" après quelques secondes).

## 9. Sauvegardes

Le module **Sauvegarde** de l'espace admin détecte automatiquement SQLite
(via `DATABASE_URL`) et exporte une simple copie du fichier `.db` dans
`sauvegardes/` — pense à télécharger régulièrement ce dossier depuis
l'onglet **Files** (le disque PythonAnywhere n'est pas sauvegardé par
PythonAnywhere lui-même sur le plan gratuit).

## En cas de modification du code plus tard

```bash
cd ~/gestion_scolaire
git pull                      # ou redépose le .zip mis à jour
workon venv-scolaire
pip install -r requirements.txt   # si de nouvelles dépendances sont apparues
```
Puis, si le schéma de la base a changé, lance le script `migrer_*.py`
correspondant (ex. `python migrer_api_tokens.py`) — jamais `init_db_production.py`
de nouveau, qui écraserait les données déjà saisies. Enfin, **Reload**
dans l'onglet Web.

## Limites du compte gratuit à garder en tête

- **Un seul webapp** actif à la fois sur le compte.
- **CPU limité** par jour (l'app se met en veille/ralentit si le quota est
  dépassé, sans casser les données) — largement suffisant pour l'usage
  ponctuel d'un seul établissement.
- **Domaine imposé** : `tonpseudo.pythonanywhere.com` (pas de nom de
  domaine personnalisé sur le plan gratuit).
- Le site doit être **rechargé manuellement** (bouton Reload) après tout
  changement de code — pas de redéploiement automatique.
