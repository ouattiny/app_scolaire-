"""
Modèles de la base de données - Gestion Scolaire EPC DA-AWAT EL ISLAMIYAT BOUAKE
Toutes les tables décrites dans le cahier des charges (section 3).
"""
from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


# ---------------------------------------------------------------------------
# 0. Année scolaire — pivot de toute la séparation des données par année
# ---------------------------------------------------------------------------
class AnneeScolaire(db.Model):
    """
    Chaque année scolaire est une partition indépendante des données
    (élèves, classes, professeurs, matières, notes, absences, paiements).
    Une seule année a le statut "active" à la fois : c'est celle dans
    laquelle les nouvelles saisies (élève, note, paiement...) sont
    automatiquement classées. Les années "archivee" restent entièrement
    consultables mais ne reçoivent plus de nouvelles saisies.
    """
    __tablename__ = "annee_scolaire"
    id = db.Column(db.Integer, primary_key=True)
    libelle = db.Column(db.String(20), nullable=False, unique=True)  # "2025-2026"
    date_debut = db.Column(db.String(10))  # jj/mm/aaaa
    date_fin = db.Column(db.String(10))  # jj/mm/aaaa
    statut = db.Column(db.String(20), nullable=False, default="active")  # "active" / "archivee"
    date_creation = db.Column(db.DateTime, default=datetime.utcnow)


def _annee_active_id():
    """
    Callable utilisé comme valeur par défaut sur les colonnes
    annee_scolaire_id : si le code appelant (formulaire, script) ne
    précise pas explicitement une année, la ligne est automatiquement
    rattachée à l'année scolaire active plutôt que de provoquer une
    erreur ou de rester orpheline. Cela permet d'introduire le schéma
    multi-années sans devoir réécrire tout de suite chaque route qui crée
    un Eleve/Classe/Professeur/Matiere/Trimestre (fait en phase 2).
    """
    annee = db.session.execute(
        db.select(AnneeScolaire).filter_by(statut="active")
    ).scalars().first()
    return annee.id if annee else None


# ---------------------------------------------------------------------------
# 1. Établissement
# ---------------------------------------------------------------------------
class Etablissement(db.Model):
    __tablename__ = "etablissement"
    id = db.Column(db.Integer, primary_key=True)
    nom = db.Column(db.String(200), nullable=False)
    code_creation = db.Column(db.String(50))
    statut = db.Column(db.String(50))  # Privée / Publique
    drena = db.Column(db.String(100))
    annee_scolaire = db.Column(db.String(20))  # ex: "2025-2026" — libellé d'affichage ; la
    # séparation réelle des données se fait désormais via AnneeScolaire (voir plus haut).
    email = db.Column(db.String(150))
    logo_path = db.Column(db.String(255))
    nom_directeur = db.Column(db.String(150))
    nom_censeur = db.Column(db.String(150))
    nom_educateur = db.Column(db.String(150))
    nom_chef_etablissement = db.Column(db.String(150))


# ---------------------------------------------------------------------------
# 2. Niveau & Classe
# ---------------------------------------------------------------------------
class Niveau(db.Model):
    __tablename__ = "niveau"
    id = db.Column(db.Integer, primary_key=True)
    nom = db.Column(db.String(20), nullable=False, unique=True)  # 6e, 5e, 4e, 3e, 2nde, 1ère, Terminale
    # "premier_cycle" (6e à 3e) ou "second_cycle" (2nde à Terminale) — la 2nde
    # appartient TOUJOURS au second cycle, jamais au premier.
    cycle = db.Column(db.String(20), nullable=False, default="premier_cycle")
    classes = db.relationship("Classe", backref="niveau", lazy=True)


class Classe(db.Model):
    __tablename__ = "classe"
    id = db.Column(db.Integer, primary_key=True)
    nom = db.Column(db.String(50), nullable=False)  # ex: "3eme A"
    niveau_id = db.Column(db.Integer, db.ForeignKey("niveau.id"), nullable=False, index=True)
    # Chaque année scolaire a ses propres classes : "3eme A" en 2025-2026 et
    # "3eme A" en 2026-2027 sont deux lignes distinctes (même nom, id différent).
    # Tout ce qui dépend de la classe (affectations, emploi du temps, notes,
    # frais de scolarité...) hérite donc automatiquement de son année via ce lien.
    annee_scolaire_id = db.Column(db.Integer, db.ForeignKey("annee_scolaire.id"), nullable=False, index=True, default=_annee_active_id)
    eleves = db.relationship("Eleve", backref="classe", lazy=True)
    annee = db.relationship("AnneeScolaire")

    __table_args__ = (
        db.UniqueConstraint("nom", "annee_scolaire_id", name="uq_classe_nom_annee"),
    )

    @property
    def effectif(self):
        return len(self.eleves)


# ---------------------------------------------------------------------------
# 3. Matière & Coefficient
# ---------------------------------------------------------------------------
class Matiere(db.Model):
    __tablename__ = "matiere"
    id = db.Column(db.Integer, primary_key=True)
    nom = db.Column(db.String(100), nullable=False)
    # Coefficient par défaut, uniquement utilisé pour préremplir le
    # formulaire d'affectation ; le coefficient réellement appliqué aux
    # calculs est celui de l'Affectation (peut varier selon la classe/niveau).
    coefficient = db.Column(db.Float, nullable=False, default=1)
    groupe = db.Column(db.String(20), default="Autres")  # Lettres / Sciences / Autres
    annee_scolaire_id = db.Column(db.Integer, db.ForeignKey("annee_scolaire.id"), nullable=False, index=True, default=_annee_active_id)
    annee = db.relationship("AnneeScolaire")

    __table_args__ = (
        db.UniqueConstraint("nom", "annee_scolaire_id", name="uq_matiere_nom_annee"),
    )


# ---------------------------------------------------------------------------
# 4. Professeur
# ---------------------------------------------------------------------------
class Professeur(db.Model):
    __tablename__ = "professeur"
    id = db.Column(db.Integer, primary_key=True)
    nom = db.Column(db.String(100), nullable=False)
    prenoms = db.Column(db.String(150))
    annee_scolaire_id = db.Column(db.Integer, db.ForeignKey("annee_scolaire.id"), nullable=False, index=True, default=_annee_active_id)
    annee = db.relationship("AnneeScolaire")

    def nom_complet(self):
        return f"Mr {self.nom}" if not self.prenoms else f"{self.prenoms} {self.nom}"

    def nom_pour_bulletin(self):
        """
        Nom affiché sur les bulletins : Nom suivi du Prénom (ordre exigé
        pour ce document), contrairement à nom_complet() utilisé partout
        ailleurs dans l'appli (listes, affectations, pointage...) qui
        garde l'ordre Prénom puis Nom.
        """
        return f"Mr {self.nom}" if not self.prenoms else f"{self.nom} {self.prenoms}"


# ---------------------------------------------------------------------------
# 5. Affectation (Professeur x Classe x Matière)
# ---------------------------------------------------------------------------
class Affectation(db.Model):
    """
    Table pivot CLASSE + MATIÈRE : c'est elle qui détermine si une matière
    est enseignée dans une classe donnée (et avec quel coefficient), pas
    une liste globale de matières. Une matière qui existe dans Matiere
    (liste générale de l'année) mais n'a AUCUNE ligne Affectation active
    pour une classe donnée n'apparaît jamais dans les notes, moyennes,
    classements ni bulletins de cette classe — voir _calculer_notes_
    classe_trimestre() dans calculs.py, point d'entrée unique de tout le
    moteur de calcul, qui ne lit jamais que les affectations de LA classe
    demandée.
    """
    __tablename__ = "affectation"
    id = db.Column(db.Integer, primary_key=True)
    # Nullable : une matière peut être activée pour une classe (avec son
    # coefficient) avant même qu'un professeur ne lui soit assigné — les
    # deux étapes (configurer le programme de la classe / assigner qui
    # l'enseigne) sont volontairement indépendantes.
    professeur_id = db.Column(db.Integer, db.ForeignKey("professeur.id"), nullable=True, index=True)
    classe_id = db.Column(db.Integer, db.ForeignKey("classe.id"), nullable=False, index=True)
    matiere_id = db.Column(db.Integer, db.ForeignKey("matiere.id"), nullable=False, index=True)
    # Le coefficient est propre à l'affectation (classe + matière) et non à la
    # matière seule : une même matière peut avoir un coefficient différent
    # en 6e/5e qu'en 4e/3e ou qu'en 1ère/Terminale. Prérempli avec le
    # coefficient par défaut de la matière à la création, mais modifiable
    # ensuite indépendamment pour chaque classe.
    coefficient = db.Column(db.Float, nullable=False, default=1)
    # Désactiver une matière pour une classe ne supprime jamais la ligne
    # (ni son coefficient, ni le professeur, ni les notes déjà saisies) :
    # elle disparaît simplement des notes/moyennes/classements/bulletins
    # tant qu'elle reste désactivée, sans perdre l'historique.
    active = db.Column(db.Boolean, nullable=False, default=True)
    # Ordre d'affichage choisi par l'administrateur pour cette classe
    # (saisie des notes, tableaux, bulletins, statistiques, impressions).
    ordre_affichage = db.Column(db.Integer, nullable=False, default=0)

    professeur = db.relationship("Professeur")
    classe = db.relationship("Classe")
    matiere = db.relationship("Matiere")

    __table_args__ = (
        db.UniqueConstraint("classe_id", "matiere_id", name="uq_classe_matiere"),
    )


# ---------------------------------------------------------------------------
# 6. Élève
# ---------------------------------------------------------------------------
class Eleve(db.Model):
    __tablename__ = "eleve"
    id = db.Column(db.Integer, primary_key=True)
    matricule = db.Column(db.String(50), nullable=False)
    nom = db.Column(db.String(100), nullable=False)
    prenoms = db.Column(db.String(150), nullable=False)
    sexe = db.Column(db.String(1), nullable=False)  # M / F
    date_naissance = db.Column(db.String(10))  # jj/mm/aaaa
    lieu_naissance = db.Column(db.String(100))
    photo_path = db.Column(db.String(255))
    classe_id = db.Column(db.Integer, db.ForeignKey("classe.id"), nullable=False, index=True)
    # Redondant avec classe.annee_scolaire_id mais stocké directement ici :
    # permet de retrouver/filtrer tous les élèves d'une année sans jointure,
    # et sert de filet de sécurité si un jour une classe est déplacée.
    annee_scolaire_id = db.Column(db.Integer, db.ForeignKey("annee_scolaire.id"), nullable=False, index=True, default=_annee_active_id)
    annee = db.relationship("AnneeScolaire")

    __table_args__ = (
        db.UniqueConstraint("matricule", "annee_scolaire_id", name="uq_eleve_matricule_annee"),
    )

    def nom_complet(self):
        return f"{self.nom} {self.prenoms}"


# ---------------------------------------------------------------------------
# 6bis. Contact parent (module Contact Parents)
# ---------------------------------------------------------------------------
class ContactParent(db.Model):
    __tablename__ = "contact_parent"
    id = db.Column(db.Integer, primary_key=True)
    eleve_id = db.Column(db.Integer, db.ForeignKey("eleve.id"), nullable=False, index=True)
    nom_prenom = db.Column(db.String(150), nullable=False)
    fonction = db.Column(db.String(20), nullable=False)  # Mère / Père / Tuteur / Autre
    telephone = db.Column(db.String(30), nullable=False)

    eleve = db.relationship("Eleve", backref="contacts_parents")


# ---------------------------------------------------------------------------
# Scolarité : frais, échéancier flexible et paiements
# ---------------------------------------------------------------------------
class FraisScolarite(db.Model):
    """Montant total de la scolarité d'une classe, pour une année scolaire."""
    __tablename__ = "frais_scolarite"
    id = db.Column(db.Integer, primary_key=True)
    classe_id = db.Column(db.Integer, db.ForeignKey("classe.id"), nullable=False, index=True)
    annee_scolaire = db.Column(db.String(20), nullable=False)
    montant_total = db.Column(db.Float, nullable=False)

    classe = db.relationship("Classe")
    tranches = db.relationship(
        "EcheancierTranche", backref="frais_scolarite",
        order_by="EcheancierTranche.trimestre_associe", cascade="all, delete-orphan",
    )

    __table_args__ = (
        db.UniqueConstraint("classe_id", "annee_scolaire", name="uq_frais_classe_annee"),
    )


class EcheancierTranche(db.Model):
    """
    Une tranche de l'échéancier de paiement (nombre de tranches libre :
    3, 4 ou plus, au choix de l'administration). Chaque tranche est
    rattachée au trimestre à partir duquel elle est exigible.
    """
    __tablename__ = "echeancier_tranche"
    id = db.Column(db.Integer, primary_key=True)
    frais_scolarite_id = db.Column(db.Integer, db.ForeignKey("frais_scolarite.id"), nullable=False, index=True)
    nom = db.Column(db.String(100), nullable=False)  # ex: "1ère tranche"
    montant_exige = db.Column(db.Float, nullable=False)
    trimestre_associe = db.Column(db.Integer, nullable=False)  # 1, 2 ou 3
    date_limite = db.Column(db.String(10))  # jj/mm/aaaa


class Paiement(db.Model):
    """Un versement effectué par un élève (peu importe la tranche visée)."""
    __tablename__ = "paiement"
    id = db.Column(db.Integer, primary_key=True)
    eleve_id = db.Column(db.Integer, db.ForeignKey("eleve.id"), nullable=False, index=True)
    montant = db.Column(db.Float, nullable=False)
    date = db.Column(db.String(10), nullable=False)  # jj/mm/aaaa
    # Attribué automatiquement par l'application (jamais saisi à la main),
    # garanti unique.
    numero_recu = db.Column(db.String(50), unique=True)
    enregistre_par_id = db.Column(db.Integer, db.ForeignKey("utilisateur.id"), index=True)

    eleve = db.relationship("Eleve", backref="paiements")
    enregistre_par = db.relationship("Utilisateur")


# ---------------------------------------------------------------------------
# Compteur de reçus — ligne unique verrouillée (SELECT ... FOR UPDATE) pour
# générer des numéros de reçu strictement uniques et continus même avec
# plusieurs utilisateurs enregistrant des paiements en même temps. Un
# BigInteger ne sature pas avant des milliards de reçus : aucune limite
# arbitraire.
# ---------------------------------------------------------------------------
class CompteurRecu(db.Model):
    __tablename__ = "compteur_recu"
    id = db.Column(db.Integer, primary_key=True)
    dernier_numero = db.Column(db.BigInteger, nullable=False, default=0)


# ---------------------------------------------------------------------------
# Archive de fin d'année scolaire
# ---------------------------------------------------------------------------
class ArchiveDocument(db.Model):
    """
    Copie figée (HTML déjà généré) d'un bulletin ou d'une liste de classe,
    conservée telle quelle pour rester consultable et imprimable même
    après que les élèves changent de classe l'année suivante, ou que les
    coefficients/affectations soient modifiés pour la nouvelle année.
    """
    __tablename__ = "archive_document"
    id = db.Column(db.Integer, primary_key=True)
    annee_scolaire = db.Column(db.String(20), nullable=False)
    type_document = db.Column(db.String(20), nullable=False)  # "bulletin" ou "liste_classe"
    classe_nom = db.Column(db.String(50), nullable=False)
    eleve_nom = db.Column(db.String(200))  # vide pour une liste de classe
    trimestre_numero = db.Column(db.Integer)  # vide pour une liste de classe
    titre = db.Column(db.String(255), nullable=False)
    contenu_html = db.Column(db.Text, nullable=False)
    date_archivage = db.Column(db.DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# 7. Calendrier trimestriel
# ---------------------------------------------------------------------------
class Trimestre(db.Model):
    __tablename__ = "trimestre"
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)  # 1, 2, 3
    annee_scolaire = db.Column(db.String(20), nullable=False)  # libellé d'affichage, ex "2025-2026"
    # Lien réel vers la partition de données (voir AnneeScolaire en tête de
    # fichier). Rempli automatiquement avec l'année active si non précisé,
    # pour ne pas casser les écrans existants tant que la phase 2
    # (mise à jour des routes) n'est pas faite.
    annee_scolaire_id = db.Column(db.Integer, db.ForeignKey("annee_scolaire.id"), nullable=False, index=True, default=_annee_active_id)
    date_debut = db.Column(db.String(10))
    date_fin = db.Column(db.String(10))

    annee = db.relationship("AnneeScolaire")

    __table_args__ = (
        db.UniqueConstraint("numero", "annee_scolaire", name="uq_trimestre_annee"),
    )


# ---------------------------------------------------------------------------
# 8. Emploi du temps
# ---------------------------------------------------------------------------
class EmploiDuTemps(db.Model):
    __tablename__ = "emploi_du_temps"
    id = db.Column(db.Integer, primary_key=True)
    classe_id = db.Column(db.Integer, db.ForeignKey("classe.id"), nullable=False, index=True)
    jour = db.Column(db.String(10), nullable=False)  # Lundi..Samedi
    heure_debut = db.Column(db.String(5), nullable=False)  # "08:00"
    heure_fin = db.Column(db.String(5), nullable=False)
    matiere_id = db.Column(db.Integer, db.ForeignKey("matiere.id"), nullable=False, index=True)
    professeur_id = db.Column(db.Integer, db.ForeignKey("professeur.id"), nullable=False, index=True)

    classe = db.relationship("Classe")
    matiere = db.relationship("Matiere")
    professeur = db.relationship("Professeur")

    @property
    def duree_heures(self):
        h1, m1 = map(int, self.heure_debut.split(":"))
        h2, m2 = map(int, self.heure_fin.split(":"))
        return round(((h2 * 60 + m2) - (h1 * 60 + m1)) / 60, 2)


# ---------------------------------------------------------------------------
# 9. Assiduité / Pointage
# ---------------------------------------------------------------------------
class Assiduite(db.Model):
    __tablename__ = "assiduite"
    id = db.Column(db.Integer, primary_key=True)
    eleve_id = db.Column(db.Integer, db.ForeignKey("eleve.id"), nullable=False, index=True)
    emploi_du_temps_id = db.Column(db.Integer, db.ForeignKey("emploi_du_temps.id"), nullable=False, index=True)
    date = db.Column(db.String(10), nullable=False)  # jj/mm/aaaa
    justifiee = db.Column(db.Boolean, default=False)

    eleve = db.relationship("Eleve")
    creneau = db.relationship("EmploiDuTemps")


# ---------------------------------------------------------------------------
# 9bis. Absence des professeurs (module de pointage enseignants)
# ---------------------------------------------------------------------------
class AbsenceProfesseur(db.Model):
    __tablename__ = "absence_professeur"
    id = db.Column(db.Integer, primary_key=True)
    professeur_id = db.Column(db.Integer, db.ForeignKey("professeur.id"), nullable=False, index=True)
    emploi_du_temps_id = db.Column(db.Integer, db.ForeignKey("emploi_du_temps.id"), nullable=False, index=True)
    date = db.Column(db.String(10), nullable=False)  # jj/mm/aaaa
    justifiee = db.Column(db.Boolean, default=False)
    motif = db.Column(db.String(255))
    pointee_par_id = db.Column(db.Integer, db.ForeignKey("utilisateur.id"), index=True)
    date_pointage = db.Column(db.DateTime, default=datetime.utcnow)

    professeur = db.relationship("Professeur")
    creneau = db.relationship("EmploiDuTemps")
    pointee_par = db.relationship("Utilisateur")

    __table_args__ = (
        db.UniqueConstraint("professeur_id", "emploi_du_temps_id", "date", name="uq_absence_prof_creneau_date"),
    )


# ---------------------------------------------------------------------------
# 10. Notes
# ---------------------------------------------------------------------------
class Note(db.Model):
    __tablename__ = "note"
    id = db.Column(db.Integer, primary_key=True)
    eleve_id = db.Column(db.Integer, db.ForeignKey("eleve.id"), nullable=False, index=True)
    affectation_id = db.Column(db.Integer, db.ForeignKey("affectation.id"), nullable=False, index=True)
    trimestre_id = db.Column(db.Integer, db.ForeignKey("trimestre.id"), nullable=False, index=True)
    valeur = db.Column(db.Float, nullable=False)  # 0 à 20
    date_saisie = db.Column(db.DateTime, default=datetime.utcnow)

    eleve = db.relationship("Eleve")
    affectation = db.relationship("Affectation")
    trimestre = db.relationship("Trimestre")

    __table_args__ = (
        db.CheckConstraint("valeur >= 0 AND valeur <= 20", name="ck_note_intervalle"),
        db.UniqueConstraint("eleve_id", "affectation_id", "trimestre_id", name="uq_note_unique"),
    )


# ---------------------------------------------------------------------------
# 11. Audit Log
# ---------------------------------------------------------------------------
class AuditLog(db.Model):
    __tablename__ = "audit_log"
    id = db.Column(db.Integer, primary_key=True)
    table_cible = db.Column(db.String(50), nullable=False)
    enregistrement_id = db.Column(db.Integer, nullable=False)
    champ = db.Column(db.String(100))
    ancienne_valeur = db.Column(db.String(255))
    nouvelle_valeur = db.Column(db.String(255))
    auteur_id = db.Column(db.Integer, db.ForeignKey("utilisateur.id"), index=True)
    date = db.Column(db.DateTime, default=datetime.utcnow)

    auteur = db.relationship("Utilisateur")


# ---------------------------------------------------------------------------
# Utilisateurs (authentification, non listé séparément dans le cahier des
# charges mais nécessaire pour la section 4 - Gestion des rôles)
# ---------------------------------------------------------------------------
class Utilisateur(db.Model):
    __tablename__ = "utilisateur"
    id = db.Column(db.Integer, primary_key=True)
    identifiant = db.Column(db.String(80), unique=True, nullable=False)
    mot_de_passe_hash = db.Column(db.String(255), nullable=False)
    # "admin", "professeur", "directeur", "censeur" ou "chef_etablissement"
    role = db.Column(db.String(20), nullable=False)
    professeur_id = db.Column(db.Integer, db.ForeignKey("professeur.id"), nullable=True, index=True)
    # Nom affiché pour les comptes sans fiche Professeur (directeur, censeur,
    # chef d'établissement) — pour un professeur, le nom vient de Professeur.
    nom = db.Column(db.String(150))

    # ------------------------------------------------------------------
    # Verrouillage progressif des tentatives de connexion, entièrement
    # côté serveur (jamais dans la session du navigateur, qui reste sous
    # le contrôle de la personne qui se connecte — un simple nettoyage
    # des cookies suffirait à remettre un compteur client-side à zéro).
    # ------------------------------------------------------------------
    tentatives_echouees = db.Column(db.Integer, nullable=False, default=0)
    derniere_tentative = db.Column(db.DateTime)
    # 0 = jamais verrouillé, 1 = 15 min, 2 = 30 min, 3 = 1h (palier maximum,
    # ne grimpe jamais plus haut : le blocage reste toujours temporaire).
    niveau_verrouillage = db.Column(db.Integer, nullable=False, default=0)
    verrouille_depuis = db.Column(db.DateTime)
    verrouille_jusqu_a = db.Column(db.DateTime)
    derniere_connexion_reussie = db.Column(db.DateTime)
    # Un compte désactivé ne peut plus se connecter, ni depuis le portail
    # web ni depuis l'application mobile — et toute session mobile déjà
    # ouverte est révoquée immédiatement à la désactivation (voir
    # api_auth.revoquer_tous_les_jetons, appelée depuis routes_admin.py).
    # Toujours True par défaut : aucun compte existant n'est désactivé par
    # cette colonne lors de la migration.
    actif = db.Column(db.Boolean, nullable=False, default=True)

    professeur = db.relationship("Professeur")

    def nom_affiche(self):
        if self.professeur:
            return self.professeur.nom_complet()
        return self.nom or self.identifiant

    LONGUEUR_MIN_MOT_DE_PASSE = 8

    def set_password(self, mot_de_passe):
        """
        Refuse tout mot de passe trop court AVANT de le hasher : sans ce
        garde-fou, rien n'empêchait un compte (y compris admin) d'être
        créé ou modifié avec un mot de passe d'un seul caractère, ce qui
        rend le verrouillage progressif et le hachage bcrypt sans objet
        (un mot de passe trivial se devine sans même avoir besoin de
        force brute). Lève ValueError pour que l'appelant (routes_admin,
        routes_auth) l'affiche comme une erreur de formulaire normale.
        """
        if not mot_de_passe or len(mot_de_passe) < self.LONGUEUR_MIN_MOT_DE_PASSE:
            raise ValueError(
                f"Le mot de passe doit contenir au moins {self.LONGUEUR_MIN_MOT_DE_PASSE} caractères."
            )
        self.mot_de_passe_hash = generate_password_hash(mot_de_passe)

    def check_password(self, mot_de_passe):
        return check_password_hash(self.mot_de_passe_hash, mot_de_passe)

    def actuellement_verrouille(self):
        return bool(self.verrouille_jusqu_a and self.verrouille_jusqu_a > datetime.utcnow())

    def secondes_avant_deblocage(self):
        if not self.actuellement_verrouille():
            return 0
        return max(0, int((self.verrouille_jusqu_a - datetime.utcnow()).total_seconds()))


# ---------------------------------------------------------------------------
# Journal de sécurité des connexions (section 16 du cahier des charges
# "rate limiting et verrouillage") — une ligne par évènement, jamais
# modifiée après coup, pour garder une vraie trace d'audit.
# ---------------------------------------------------------------------------
class JournalConnexion(db.Model):
    __tablename__ = "journal_connexion"
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    # Toujours renseigné, même si l'identifiant saisi ne correspond à
    # aucun compte (utile pour repérer un balayage d'identifiants).
    identifiant_saisi = db.Column(db.String(80))
    utilisateur_id = db.Column(db.Integer, db.ForeignKey("utilisateur.id"), nullable=True, index=True)
    adresse_ip = db.Column(db.String(45))
    # "connexion_reussie" / "tentative_echouee" / "compte_verrouille" /
    # "compte_deverrouille" / "deverrouillage_administrateur"
    type_evenement = db.Column(db.String(30), nullable=False)
    niveau_verrouillage = db.Column(db.Integer)

    utilisateur = db.relationship("Utilisateur")


# ---------------------------------------------------------------------------
# Jetons d'authentification de l'application mobile VIEW (voir
# app/api_auth.py pour la logique d'émission/vérification). Jetons
# opaques choisis plutôt qu'un JWT signé : seule la base de données du
# serveur fait autorité, donc une révocation (déconnexion, compte
# désactivé) est instantanée, contrairement à un JWT stateless qui
# resterait valide jusqu'à expiration même après révocation côté serveur.
# ---------------------------------------------------------------------------
class ApiToken(db.Model):
    __tablename__ = "api_token"
    id = db.Column(db.Integer, primary_key=True)
    utilisateur_id = db.Column(db.Integer, db.ForeignKey("utilisateur.id"), nullable=False, index=True)
    # Seul le hash SHA-256 du jeton est stocké — jamais le jeton en
    # clair, exactement comme mot_de_passe_hash pour les mots de passe.
    token_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    type = db.Column(db.String(20), nullable=False)  # "acces" ou "rafraichissement"
    # Regroupe les 2 jetons (accès + rafraîchissement) créés lors d'une
    # même connexion mobile, pour pouvoir les révoquer ensemble à la
    # déconnexion sans toucher aux autres appareils connectés du même
    # utilisateur.
    groupe_session = db.Column(db.String(36), nullable=False, index=True)
    appareil = db.Column(db.String(150))  # ex: "Téléphone de Yaya" — facultatif, informatif
    ip_creation = db.Column(db.String(45))
    cree_le = db.Column(db.DateTime, default=datetime.utcnow)
    expire_le = db.Column(db.DateTime, nullable=False, index=True)
    dernier_usage = db.Column(db.DateTime)
    revoque_le = db.Column(db.DateTime, index=True)

    utilisateur = db.relationship("Utilisateur")
