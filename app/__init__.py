import os
import ssl
from pathlib import Path
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
from flask import Flask, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix
from .models import db
from .extensions import limiter, csrf


def create_app(config=None):
    app = Flask(__name__)

    base_dir = Path(__file__).resolve().parent.parent
    instance_dir = base_dir / "instance"
    instance_dir.mkdir(exist_ok=True)
    export_dir = base_dir / "sauvegardes"
    export_dir.mkdir(exist_ok=True)
    uploads_dir = base_dir / "app" / "static" / "uploads"
    uploads_dir.mkdir(exist_ok=True, parents=True)

    # ------------------------------------------------------------------
    # Base de données : SQLite par défaut (fichier local, sans serveur —
    # c'est ce que permet un compte PythonAnywhere GRATUIT, qui ne peut
    # faire aucune connexion sortante vers un serveur de base de données,
    # ni PostgreSQL hébergé par PythonAnywhere lui-même (payant) ni
    # PostgreSQL externe). PostgreSQL reste utilisable en définissant
    # DATABASE_URL (ex. pour un déploiement futur sur un compte payant,
    # ou en local si tu préfères) — le pilote pg8000 (100% Python, aucune
    # compilation native) est alors imposé automatiquement.
    # ------------------------------------------------------------------
    database_url = os.getenv("DATABASE_URL", f"sqlite:///{instance_dir / 'gestion_scolaire.db'}")
    est_postgres = database_url.startswith("postgres")
    ssl_context_pg8000 = None
    if est_postgres:
        # Certains hébergeurs fournissent une URL "postgres://" (ancien
        # schéma), que SQLAlchemy 2.x n'accepte plus : on la corrige
        # silencieusement.
        if database_url.startswith("postgres://"):
            database_url = database_url.replace("postgres://", "postgresql://", 1)

        # Fournisseurs hébergés (Neon, Render Postgres, Supabase, RDS...) :
        # leur URL de connexion inclut presque toujours "?sslmode=require"
        # ou "?sslmode=verify-full" en paramètre de requête — un usage
        # standard avec le pilote psycopg2, mais que le pilote pg8000
        # (utilisé ici) ne comprend PAS : passé tel quel, SQLAlchemy le
        # transmet à pg8000.connect() comme argument inconnu, qui lève
        # aussitôt une erreur de connexion. On retire donc ce paramètre
        # de l'URL et on active nous-mêmes le SSL, de la façon que
        # pg8000 attend réellement (un objet ssl.SSLContext passé via
        # connect_args — voir plus bas).
        morceaux = urlparse(database_url)
        parametres = dict(parse_qsl(morceaux.query))
        mode_ssl = parametres.pop("sslmode", None) or parametres.pop("ssl", None)
        # "channel_binding" (Neon l'ajoute parfois par défaut, en plus de
        # sslmode) est lui aussi un paramètre propre à psycopg — pg8000 ne
        # le reconnaît pas non plus et lèverait la même erreur si on le
        # laissait dans l'URL.
        parametres.pop("channel_binding", None)
        if mode_ssl and mode_ssl.lower() not in ("disable", "false", "0"):
            ssl_context_pg8000 = ssl.create_default_context()
            if mode_ssl.lower() in ("require", "true", "1", "prefer", "allow"):
                # "require" chiffre la connexion sans vérifier le certificat
                # du serveur — c'est ce que fournissent la plupart des URL
                # Neon par défaut. "verify-full"/"verify-ca" (ci-dessous)
                # vérifient en plus l'identité du serveur.
                ssl_context_pg8000.check_hostname = False
                ssl_context_pg8000.verify_mode = ssl.CERT_NONE
        database_url = urlunparse(morceaux._replace(query=urlencode(parametres)))

        # Si l'URL ne précise pas déjà un pilote (postgresql+xxx://), on
        # impose pg8000 plutôt que de laisser SQLAlchemy choisir psycopg2
        # par défaut (qui exigerait une compilation native).
        if database_url.startswith("postgresql://"):
            database_url = database_url.replace("postgresql://", "postgresql+pg8000://", 1)

    # ------------------------------------------------------------------
    # Bascule production / développement local. En local (HTTP simple sur
    # le réseau Wi-Fi de l'établissement, sans certificat), les cookies
    # "Secure" et la redirection forcée HTTPS empêcheraient toute
    # connexion — on ne les active donc que si FORCE_HTTPS=true est
    # explicitement positionné (déploiement réel derrière HTTPS).
    # ------------------------------------------------------------------
    force_https = os.getenv("FORCE_HTTPS", "false").strip().lower() == "true"

    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "change-moi-avant-la-mise-en-production"),
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        # Dimensionnement du pool de connexions : uniquement pertinent
        # pour un serveur de base de données distant (PostgreSQL) — un
        # fichier SQLite local n'a pas de "connexions" à mettre en pool
        # au sens réseau, et passer pool_size/max_overflow à ce pilote
        # lèverait une erreur (mauvaise classe de pool). check_same_thread
        # =False est nécessaire côté SQLite car Waitress/le serveur de
        # PythonAnywhere traite les requêtes sur plusieurs threads.
        SQLALCHEMY_ENGINE_OPTIONS=(
            {
                "pool_pre_ping": True,
                "pool_size": 20,
                "max_overflow": 30,
                "pool_recycle": 1800,
                **({"connect_args": {"ssl_context": ssl_context_pg8000}} if ssl_context_pg8000 else {}),
            }
            if est_postgres else
            {
                "pool_pre_ping": True,
                "connect_args": {"check_same_thread": False},
            }
        ),
        DATABASE_URL=database_url,
        EXPORT_DIR=export_dir,
        FORCE_HTTPS=force_https,

        # Taille maximale d'une requête entrante (photo d'élève, logo de
        # l'établissement) : 8 Mo. Sans cette limite, Flask accepterait un
        # envoi de n'importe quelle taille — un envoi (volontaire ou non)
        # de plusieurs centaines de Mo saturerait la mémoire et le disque
        # du serveur, qui n'a pas les ressources d'un hébergeur dédié
        # (déploiement type PythonAnywhere gratuit).
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,

        # ---------------------- Cookies de session ----------------------
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=force_https,
        PERMANENT_SESSION_LIFETIME=8 * 60 * 60,  # 8h : une journée de classe

        # WTF_CSRF_TIME_LIMIT=None : le jeton CSRF ne périme jamais dans la
        # session (formulaires parfois laissés ouverts longtemps en salle
        # des profs) ; il reste lié à la session et invalidé à la déconnexion.
        WTF_CSRF_TIME_LIMIT=None,
    )
    if config:
        app.config.update(config)

    db.init_app(app)
    limiter.init_app(app)
    csrf.init_app(app)

    # ------------------------------------------------------------------
    # Derrière un reverse proxy (PythonAnywhere, Render, Nginx...), Flask
    # reçoit les requêtes en HTTP en interne même quand le visiteur est
    # en HTTPS côté navigateur — le proxy l'indique via l'en-tête
    # X-Forwarded-Proto. Sans ce correctif, Flask-Talisman (force_https)
    # croit que la requête est toujours en HTTP et la redirige sans fin
    # vers HTTPS (boucle de redirection infinie). ProxyFix lit cet
    # en-tête pour que Flask connaisse le protocole réel. Sans hébergeur
    # derrière un proxy (usage local sur le réseau de l'école), cet
    # en-tête est simplement absent et ProxyFix n'a aucun effet.
    # ------------------------------------------------------------------
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

    # ------------------------------------------------------------------
    # En-têtes de sécurité HTTP (CSP, X-Frame-Options, X-Content-Type-
    # Options...). L'app charge les polices Space Grotesk/Inter depuis
    # Google Fonts (voir base.html/connexion.html) — ce sont les deux
    # SEULES origines externes autorisées ci-dessous, tout le reste
    # continue de venir uniquement de /static. Flask-Talisman force
    # aussi HTTPS quand FORCE_HTTPS=true.
    # ------------------------------------------------------------------
    from flask_talisman import Talisman
    Talisman(
        app,
        force_https=force_https,
        strict_transport_security=force_https,
        session_cookie_secure=force_https,
        content_security_policy={
            "default-src": "'self'",
            "img-src": "'self' data:",
            "style-src": "'self' 'unsafe-inline' https://fonts.googleapis.com",
            "font-src": "'self' https://fonts.gstatic.com",
            "script-src": "'self' 'unsafe-inline'",
        },
    )

    @app.context_processor
    def injecter_etablissement():
        from .models import Etablissement
        return dict(etablissement_app=Etablissement.query.first())

    # Année scolaire active disponible dans TOUS les gabarits (barre
    # supérieure notamment), sans que chaque route ait à la passer
    # explicitement à render_template.
    @app.context_processor
    def injecter_annee_active():
        from .annee import annee_active
        return dict(annee_active_globale=annee_active())

    # Utilisateur connecté disponible partout (menu du profil dans la
    # barre supérieure), sans requête supplémentaire à écrire dans
    # chaque route existante.
    @app.context_processor
    def injecter_utilisateur_connecte():
        from flask import session
        from .models import Utilisateur
        user_id = session.get("user_id")
        return dict(utilisateur_connecte_obj=Utilisateur.query.get(user_id) if user_id else None)

    # Libellé complet d'un trimestre ("Premier trimestre" plutôt que "T1"),
    # utilisé dans tous les gabarits pour désigner un trimestre auprès de
    # l'utilisateur — un seul endroit à corriger si le libellé doit un
    # jour changer.
    LIBELLES_TRIMESTRE = {1: "Premier trimestre", 2: "Deuxième trimestre", 3: "Troisième trimestre"}

    @app.context_processor
    def injecter_libelle_trimestre():
        def libelle_trimestre(numero):
            return LIBELLES_TRIMESTRE.get(numero, f"Trimestre {numero}")
        return dict(libelle_trimestre=libelle_trimestre)

    from .routes_auth import bp as auth_bp
    from .routes_admin import bp as admin_bp
    from .routes_professeur import bp as professeur_bp
    from .routes_bulletin import bp as bulletin_bp
    from .routes_emploi_du_temps import bp as emploi_bp
    from .routes_pointage import bp as pointage_bp
    from .routes_direction import bp as direction_bp
    from .routes_archive import bp as archives_bp
    from .routes_scolarite import bp as scolarite_bp
    from .routes_secretariat import bp as secretariat_bp
    from .routes_api import bp as api_bp
    from .routes_view import bp as view_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(professeur_bp)
    app.register_blueprint(bulletin_bp)
    app.register_blueprint(emploi_bp)
    app.register_blueprint(pointage_bp)
    app.register_blueprint(direction_bp)
    app.register_blueprint(archives_bp)
    app.register_blueprint(scolarite_bp)
    app.register_blueprint(secretariat_bp)

    # L'API mobile (VIEW) s'authentifie par jeton porté dans l'en-tête
    # Authorization, jamais par cookie de session : elle est donc
    # exemptée de la protection CSRF, qui ne couvre que les requêtes
    # envoyées automatiquement par un navigateur via un cookie.
    app.register_blueprint(api_bp)
    csrf.exempt(api_bp)

    # Le shell de l'app mobile VIEW est une simple page GET (pas de
    # formulaire côté serveur, toute la logique passe par l'API JSON
    # déjà exemptée ci-dessus) : rien à exempter ici, CSRFProtect ne
    # protège que les requêtes qui modifient un état.
    app.register_blueprint(view_bp)

    # Toute route /api/... répond en JSON, y compris ses erreurs — un
    # visiteur non connecté sur une route web est redirigé vers la page
    # de connexion, mais renvoyer une redirection HTML à une application
    # mobile qui attend du JSON casserait son parsing. On intercepte donc
    # les erreurs HTTP standard pour ce préfixe avant qu'elles ne
    # produisent une page HTML.
    from flask import jsonify

    @app.errorhandler(404)
    def erreur_404(erreur):
        if request.path.startswith("/api/"):
            return jsonify({"erreur": "Ressource introuvable."}), 404
        return erreur, 404

    # Déclenché quand l'envoi dépasse MAX_CONTENT_LENGTH (ci-dessus) —
    # message clair plutôt que la page brute "Request Entity Too Large".
    @app.errorhandler(413)
    def erreur_fichier_trop_gros(erreur):
        from flask import flash, redirect, request as req, url_for as _url_for
        if req.path.startswith("/api/"):
            return jsonify({"erreur": "Fichier envoyé trop volumineux (8 Mo maximum)."}), 413
        flash("Le fichier envoyé est trop volumineux (8 Mo maximum).", "danger")
        return redirect(req.referrer or _url_for("accueil")), 413

    from flask import redirect, url_for, session

    # ------------------------------------------------------------------
    # Toute erreur serveur non prévue (500) affiche un message
    # professionnel à l'utilisateur au lieu de la page brute
    # "Internal Server Error" ; les détails techniques (traceback complet)
    # restent uniquement dans les logs du serveur, via app.logger.
    # ------------------------------------------------------------------
    @app.errorhandler(500)
    def erreur_serveur(erreur):
        app.logger.exception("Erreur serveur non gérée")
        return render_template("erreurs/500.html"), 500

    @app.route("/")
    def accueil():
        if not session.get("user_id"):
            return redirect(url_for("auth.connexion"))
        from .models import Etablissement
        etablissement = Etablissement.query.first()
        return render_template("accueil.html", etablissement=etablissement)
    with app.app_context():
    db.create_all()
    
    return app
