"""
Point d'accès unique à l'année scolaire active, et bascule vers une
nouvelle année scolaire (voir /home/claude/design/architecture-annees-scolaires.md
pour la conception complète — copie à conserver avec le projet).

Toute vue "opérationnelle" (saisie de note, pointage, paiement, création
d'élève...) doit passer par annee_active() plutôt que de choisir une année
elle-même, pour garantir qu'une seule et même année soit active à la fois
dans toute l'application.
"""
from datetime import datetime
from .models import db, AnneeScolaire, Etablissement


def annee_active():
    """Renvoie l'objet AnneeScolaire actuellement active, ou None s'il n'y
    en a encore aucune (base neuve, avant la toute première initialisation)."""
    return db.session.execute(
        db.select(AnneeScolaire).filter_by(statut="active")
    ).scalars().first()


def annee_active_id():
    annee = annee_active()
    return annee.id if annee else None


def annees_archivees():
    """Toutes les années archivées, les plus récentes d'abord — pour peupler
    le sélecteur d'année dans les écrans d'archives."""
    return db.session.execute(
        db.select(AnneeScolaire)
        .filter_by(statut="archivee")
        .order_by(AnneeScolaire.date_creation.desc())
    ).scalars().all()


def toutes_les_annees():
    return db.session.execute(
        db.select(AnneeScolaire).order_by(AnneeScolaire.date_creation.desc())
    ).scalars().all()


def creer_premiere_annee(libelle, date_debut=None, date_fin=None):
    """
    À appeler une seule fois, à l'installation initiale de l'application
    (ou par le script de migration, pour une base déjà existante) : crée
    la toute première AnneeScolaire et la marque active. N'écrase rien si
    une année active existe déjà.
    """
    existante = annee_active()
    if existante:
        return existante
    annee = AnneeScolaire(libelle=libelle, date_debut=date_debut, date_fin=date_fin, statut="active")
    db.session.add(annee)
    etablissement = Etablissement.query.first()
    if etablissement:
        etablissement.annee_scolaire = libelle
    db.session.commit()
    return annee


def nouvelle_annee_scolaire(libelle, date_debut=None, date_fin=None):
    """
    Bascule vers une nouvelle année scolaire (cahier des charges, section 4) :

    1. L'année active actuelle passe au statut "archivee" — ses données
       (élèves, classes, professeurs, matières, notes, absences, paiements,
       reçus, bulletins archivés) restent intactes et consultables telles
       quelles, elles ne sont ni supprimées ni modifiées.
    2. Une nouvelle AnneeScolaire est créée avec le statut "active".
    3. Aucune donnée opérationnelle n'est copiée automatiquement : les
       élèves, classes, affectations, notes, absences et paiements de la
       nouvelle année doivent être ressaisis, conformément au cahier des
       charges (section 5). Voir copier_professeurs_et_matieres() ci-dessous
       pour un raccourci optionnel, à la demande de l'administrateur
       uniquement.

    Renvoie la nouvelle AnneeScolaire active.
    """
    ancienne = annee_active()
    if ancienne:
        ancienne.statut = "archivee"

    nouvelle = AnneeScolaire(libelle=libelle, date_debut=date_debut, date_fin=date_fin, statut="active")
    db.session.add(nouvelle)

    # Le module Scolarité (frais, autorisation d'impression des bulletins
    # selon les paiements, reçus) s'appuie encore sur ce champ texte
    # historique plutôt que sur AnneeScolaire.id directement (voir
    # app/routes_scolarite.py, _annee_courante()). Sans cette mise à
    # jour, il continuerait de chercher les frais de scolarité sous
    # l'ancien libellé après la bascule, alors que Élèves/Classes/Notes
    # seraient déjà bien sur la nouvelle année — un décalage qui casserait
    # silencieusement les frais/paiements/impressions de bulletins juste
    # après chaque changement d'année.
    etablissement = Etablissement.query.first()
    if etablissement:
        etablissement.annee_scolaire = libelle

    db.session.commit()
    return nouvelle


def copier_professeurs_et_matieres(annee_source_id, annee_cible_id):
    """
    Raccourci de confort, déclenché uniquement à la demande explicite de
    l'administrateur (jamais automatiquement) : duplique la liste des
    professeurs et des matières d'une année vers une autre, pour éviter
    de retaper des listes qui changent rarement d'une année sur l'autre.
    N'importe quoi d'autre (élèves, classes, affectations, notes...) doit
    être ressaisi manuellement, conformément au cahier des charges.
    """
    from .models import Professeur, Matiere

    professeurs_source = Professeur.query.filter_by(annee_scolaire_id=annee_source_id).all()
    for p in professeurs_source:
        db.session.add(Professeur(nom=p.nom, prenoms=p.prenoms, annee_scolaire_id=annee_cible_id))

    matieres_source = Matiere.query.filter_by(annee_scolaire_id=annee_source_id).all()
    for m in matieres_source:
        db.session.add(Matiere(nom=m.nom, coefficient=m.coefficient, groupe=m.groupe, annee_scolaire_id=annee_cible_id))

    db.session.commit()


def verifier_fin_annee():
    """
    Détection de fin d'année (section 4, point 1) : à appeler par exemple à
    la connexion d'un administrateur. Compare la date de fin de l'année
    active à la date du jour et renvoie True si elle est dépassée — la
    bascule elle-même reste une action manuelle de l'administrateur
    (nouvelle_annee_scolaire), pour ne jamais couper l'accès à l'année en
    cours sans validation humaine (une bascule automatique et silencieuse
    risquerait d'archiver une année dont les derniers bulletins ou
    paiements ne sont pas encore finalisés).
    """
    annee = annee_active()
    if not annee or not annee.date_fin:
        return False
    try:
        date_fin = datetime.strptime(annee.date_fin, "%d/%m/%Y")
    except ValueError:
        return False
    return datetime.utcnow() > date_fin
