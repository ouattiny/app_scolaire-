"""
Module Archives — permet de figer (« archiver ») l'ensemble des
bulletins et listes de classe d'une année scolaire avant de démarrer la
suivante (promotion des élèves, nouvelles affectations/coefficients).
Une fois archivé, le contenu HTML est stocké tel quel : il reste
consultable et imprimable même si les données vivantes changent ensuite.
"""
from flask import Blueprint, render_template, redirect, url_for, flash, request, session, abort
from sqlalchemy.orm import joinedload
from .utils import classes_ordonnees, classes_pour_annee
from .models import db, Classe, Eleve, Trimestre, Etablissement, ArchiveDocument, AnneeScolaire, Paiement
from .auth import role_required, role_required_any
from .routes_bulletin import construire_donnees_bulletin

bp = Blueprint("archives", __name__, url_prefix="/admin/archives")

ROLES_CONSULTATION = ("admin", "directeur", "censeur", "chef_etablissement")


@bp.route("/")
@role_required_any(*ROLES_CONSULTATION)
def accueil():
    annees = [
        row[0] for row in
        db.session.query(ArchiveDocument.annee_scolaire).distinct().order_by(ArchiveDocument.annee_scolaire.desc()).all()
    ]
    annees_disponibles = [
        row[0] for row in
        db.session.query(Trimestre.annee_scolaire).distinct().order_by(Trimestre.annee_scolaire.desc()).all()
    ]
    return render_template("admin/archives_accueil.html", annees=annees, annees_disponibles=annees_disponibles)


@bp.route("/archiver", methods=["POST"])
@role_required("admin")
def archiver():
    """
    Génère et enregistre les bulletins (tous élèves x tous trimestres de
    l'année) et les listes de classe pour l'année scolaire choisie.
    Relancer l'archivage pour une même année remplace le contenu existant
    (utile si des notes ont été corrigées après un premier archivage).
    """
    annee_scolaire = request.form.get("annee_scolaire", "").strip()
    if not annee_scolaire:
        flash("Choisis une année scolaire à archiver.", "danger")
        return redirect(url_for("archives.accueil"))

    # On repart propre pour cette année, pour permettre un ré-archivage.
    ArchiveDocument.query.filter_by(annee_scolaire=annee_scolaire).delete()

    trimestres = Trimestre.query.filter_by(annee_scolaire=annee_scolaire).order_by(Trimestre.numero).all()
    if not trimestres:
        flash(f"Aucun trimestre trouvé pour l'année {annee_scolaire}.", "danger")
        return redirect(url_for("archives.accueil"))

    # IMPORTANT : on récupère les classes de L'ANNÉE CHOISIE (celle qu'on
    # archive), pas forcément l'année active. classes_ordonnees() (import
    # ci-dessus) ne renvoie que l'année active et servirait mal ici si on
    # archive une année passée après une bascule.
    annee_cible = AnneeScolaire.query.filter_by(libelle=annee_scolaire).first()
    classes_a_archiver = classes_pour_annee(annee_cible.id) if annee_cible else classes_ordonnees()

    etablissement = Etablissement.query.first()
    nb_bulletins = 0
    nb_listes = 0

    for classe in classes_a_archiver:
        eleves_tries = sorted(classe.eleves, key=lambda e: (e.nom, e.prenoms))

        # --- Liste de classe ---
        html_liste = render_template(
            "admin/liste_classe.html", classe=classe, eleves=eleves_tries, etablissement=etablissement,
        )
        db.session.add(ArchiveDocument(
            annee_scolaire=annee_scolaire, type_document="liste_classe",
            classe_nom=classe.nom, titre=f"Liste — {classe.nom}", contenu_html=html_liste,
        ))
        nb_listes += 1

        # --- Bulletins de chaque élève, pour chaque trimestre de l'année ---
        for eleve in eleves_tries:
            for trimestre in trimestres:
                donnees = construire_donnees_bulletin(eleve.id, trimestre.id)
                if donnees is None:
                    continue
                html_bulletin = render_template("bulletin.html", **donnees)
                db.session.add(ArchiveDocument(
                    annee_scolaire=annee_scolaire, type_document="bulletin",
                    classe_nom=classe.nom, eleve_nom=eleve.nom_complet(),
                    trimestre_numero=trimestre.numero,
                    titre=f"Bulletin T{trimestre.numero} — {eleve.nom_complet()} ({classe.nom})",
                    contenu_html=html_bulletin,
                ))
                nb_bulletins += 1

    db.session.commit()
    flash(f"Année {annee_scolaire} archivée : {nb_bulletins} bulletin(s) et {nb_listes} liste(s) de classe.", "success")
    return redirect(url_for("archives.consulter", annee_scolaire=annee_scolaire))


@bp.route("/<annee_scolaire>")
@role_required_any(*ROLES_CONSULTATION)
def consulter(annee_scolaire):
    classes = sorted({d.classe_nom for d in ArchiveDocument.query.filter_by(annee_scolaire=annee_scolaire).all()})

    listes = ArchiveDocument.query.filter_by(
        annee_scolaire=annee_scolaire, type_document="liste_classe"
    ).order_by(ArchiveDocument.classe_nom).all()

    bulletins = ArchiveDocument.query.filter_by(
        annee_scolaire=annee_scolaire, type_document="bulletin"
    ).order_by(ArchiveDocument.classe_nom, ArchiveDocument.eleve_nom, ArchiveDocument.trimestre_numero).all()

    classe_filtre = request.args.get("classe")
    if classe_filtre:
        bulletins = [b for b in bulletins if b.classe_nom == classe_filtre]

    # Données VIVANTES de cette année (pas seulement les documents figés
    # au moment de l'archivage) : la séparation par annee_scolaire_id
    # (voir docs/architecture-annees-scolaires.md) permet de retrouver et
    # de rechercher dans les élèves/notes/paiements réels de n'importe
    # quelle année archivée, pas uniquement dans des PDF déjà générés —
    # exigence explicite du cahier des charges (section 6 : "recherche
    # dans les archives", "consultation de l'historique des paiements").
    annee = AnneeScolaire.query.filter_by(libelle=annee_scolaire).first()
    classes_annee = classes_pour_annee(annee.id) if annee else []

    return render_template(
        "admin/archives_consulter.html",
        annee_scolaire=annee_scolaire, annee=annee, classes=classes, classe_filtre=classe_filtre,
        listes=listes, bulletins=bulletins, classes_annee=classes_annee,
    )


@bp.route("/<annee_scolaire>/classe/<int:classe_id>")
@role_required_any(*ROLES_CONSULTATION)
def eleves_classe(annee_scolaire, classe_id):
    """Liste (en lecture seule) des élèves d'une classe pour une année archivée précise."""
    classe = Classe.query.get_or_404(classe_id)
    if not classe.annee or classe.annee.libelle != annee_scolaire:
        abort(404)
    eleves = sorted(classe.eleves, key=lambda e: (e.nom, e.prenoms))
    return render_template(
        "admin/archives_classe.html", annee_scolaire=annee_scolaire, classe=classe, eleves=eleves,
    )


@bp.route("/<annee_scolaire>/paiements")
@role_required_any(*ROLES_CONSULTATION)
def paiements_annee(annee_scolaire):
    """
    Historique des paiements de l'année archivée choisie (montant total
    encaissé par jour) — équivalent, pour une année passée, de
    /admin/scolarite/historique qui ne montre que l'année active.
    """
    annee = AnneeScolaire.query.filter_by(libelle=annee_scolaire).first_or_404()
    paiements = (
        Paiement.query.join(Eleve, Paiement.eleve_id == Eleve.id)
        .filter(Eleve.annee_scolaire_id == annee.id)
        .options(joinedload(Paiement.eleve))
        .all()
    )

    totaux_par_jour = {}
    for p in paiements:
        totaux_par_jour.setdefault(p.date, 0.0)
        totaux_par_jour[p.date] += p.montant

    def _cle_tri_date(date_str):
        try:
            j, m, a = date_str.split("/")
            return (a, m, j)
        except (ValueError, AttributeError):
            return ("", "", "")

    jours = sorted(totaux_par_jour.keys(), key=_cle_tri_date, reverse=True)
    lignes_jours = [{"date": j, "total": round(totaux_par_jour[j], 2)} for j in jours]
    total_general = round(sum(p.montant for p in paiements), 2)

    return render_template(
        "admin/archives_paiements.html",
        annee_scolaire=annee_scolaire, lignes_jours=lignes_jours,
        paiements=sorted(paiements, key=lambda p: _cle_tri_date(p.date), reverse=True),
        total_general=total_general,
    )


@bp.route("/document/<int:document_id>")
@role_required_any(*ROLES_CONSULTATION)
def document(document_id):
    """Sert le contenu HTML figé tel qu'il a été archivé — aucune donnée live n'est relue."""
    doc = ArchiveDocument.query.get_or_404(document_id)
    return doc.contenu_html


@bp.route("/<annee_scolaire>/supprimer", methods=["POST"])
@role_required("admin")
def supprimer(annee_scolaire):
    ArchiveDocument.query.filter_by(annee_scolaire=annee_scolaire).delete()
    db.session.commit()
    flash(f"Archive de l'année {annee_scolaire} supprimée.", "success")
    return redirect(url_for("archives.accueil"))
