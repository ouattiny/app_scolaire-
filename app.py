"""
Point d'entrée pour un lancement local en réseau (salle des profs, Wi-Fi
de l'établissement) : `python app.py`.

⚠️ Ce fichier a été RECONSTITUÉ — il était référencé partout dans
README.md (« python app.py », structure du projet...) mais absent de
l'archive fournie. Son contenu est volontairement minimal et se limite
à ce que la documentation existante décrit sans ambiguïté (lancement du
serveur Waitress en réseau local, port 5000) : à vérifier/adapter si la
version d'origine faisait autre chose de plus spécifique.

Pour un vrai déploiement hébergé (Render, PythonAnywhere...), c'est
`wsgi.py` qui sert de point d'entrée, pas ce fichier — voir le README.
"""
from waitress import serve
from app import create_app

app = create_app()

if __name__ == "__main__":
    # host="0.0.0.0" : accessible depuis les autres appareils du même
    # réseau (pas seulement l'ordinateur serveur lui-même), comme décrit
    # dans le README ("http://<adresse-ip-du-serveur>:5000").
    serve(app, host="0.0.0.0", port=5000)
