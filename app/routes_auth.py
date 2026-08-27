from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from .models import db, Utilisateur
from .auth import login_utilisateur, logout_utilisateur
from .extensions import limiter
from .securite_connexion import (
    message_si_verrouille, enregistrer_tentative_echouee,
    enregistrer_tentative_identifiant_inconnu, enregistrer_connexion_reussie,
)

bp = Blueprint("auth", __name__)


@bp.route("/connexion", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def connexion():
    """
    Vérification du verrouillage et du mot de passe TOUJOURS côté
    serveur, à chaque requête (jamais via un compteur ou un compte à
    rebours côté navigateur, qui resterait sous le contrôle de la
    personne qui se connecte). Message générique en cas d'échec (« Identifiants
    incorrects »), qu'il s'agisse d'un identifiant inexistant ou d'un mot
    de passe erroné, pour ne pas révéler quels comptes existent.
    """
    if request.method == "POST":
        identifiant = request.form.get("identifiant", "").strip()
        mot_de_passe = request.form.get("mot_de_passe", "")
        ip = request.remote_addr

        utilisateur = Utilisateur.query.filter_by(identifiant=identifiant).first()

        if utilisateur and not utilisateur.actif:
            flash("Ce compte a été désactivé. Contactez l'administration de l'établissement.", "danger")
            return render_template("connexion.html")

        message_verrou = message_si_verrouille(utilisateur)
        if message_verrou:
            flash(message_verrou, "danger")
            return render_template("connexion.html", secondes_restantes=utilisateur.secondes_avant_deblocage())

        if utilisateur and utilisateur.check_password(mot_de_passe):
            enregistrer_connexion_reussie(utilisateur, ip=ip)
            login_utilisateur(utilisateur)
            if utilisateur.role == "admin":
                return redirect(url_for("admin.tableau_de_bord"))
            if utilisateur.role == "professeur":
                return redirect(url_for("professeur.tableau_de_bord"))
            if utilisateur.role == "secretaire":
                return redirect(url_for("secretariat.accueil"))
            return redirect(url_for("direction.accueil"))

        if utilisateur:
            enregistrer_tentative_echouee(utilisateur, ip=ip)
            # Le compte vient peut-être de basculer en verrouillage à
            # l'instant : si c'est le cas, on l'annonce tout de suite
            # plutôt que d'attendre la tentative suivante.
            message_verrou = message_si_verrouille(utilisateur)
            if message_verrou:
                flash(message_verrou, "danger")
                return render_template("connexion.html", secondes_restantes=utilisateur.secondes_avant_deblocage())
            flash("Identifiants incorrects.", "danger")
        else:
            enregistrer_tentative_identifiant_inconnu(identifiant, ip=ip)
            flash("Identifiants incorrects.", "danger")

    return render_template("connexion.html")


@bp.route("/deconnexion")
def deconnexion():
    logout_utilisateur()
    flash("Vous êtes déconnecté.", "info")
    return redirect(url_for("auth.connexion"))
