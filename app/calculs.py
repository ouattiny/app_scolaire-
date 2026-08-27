"""
Moteur de calcul - moyennes, classement, conduite, sanctions/distinctions.
Toute la logique métier décrite en section 5.2 et 5.3 du cahier des charges
est centralisée ici, séparée des routes, pour rester facile à tester.

IMPORTANT (passage à l'échelle) : toutes les fonctions "par classe"
s'appuient sur _notes_classe_trimestre(), qui ne fait qu'une poignée de
requêtes groupées (affectations, élèves, TOUTES les notes en une fois,
TOUTES les absences en une fois) puis calcule moyennes/rangs en mémoire.
L'ancienne version faisait une requête par élève x par matière x par
autre élève de la classe (explosion en N² pour classer une seule
classe) — invivable au-delà de quelques dizaines d'élèves. Le résultat
est en plus mis en cache le temps d'une requête HTTP (flask.g), pour
qu'une même page qui appelle plusieurs fonctions sur la même classe/
trimestre ne relance pas les mêmes requêtes.
"""
from datetime import datetime
from flask import g
from .models import db, Note, Affectation, Eleve, Assiduite, EmploiDuTemps, Trimestre, Classe, AnneeScolaire


def _date_dans_periode(date_str, date_debut, date_fin):
    """
    Compare des dates jj/mm/aaaa chronologiquement (jamais en texte brut :
    "05/01/2026" >= "16/09/2025" est FAUX en comparaison de chaînes, alors
    que janvier 2026 est bien après septembre 2025).
    """
    try:
        d = datetime.strptime(date_str, "%d/%m/%Y")
        deb = datetime.strptime(date_debut, "%d/%m/%Y")
        fin = datetime.strptime(date_fin, "%d/%m/%Y")
        return deb.date() <= d.date() <= fin.date()
    except (ValueError, TypeError):
        return False


# =============================================================================
# Cœur du moteur : une seule volée de requêtes par (classe, trimestre)
# =============================================================================
def _cle_conduite(nom_matiere):
    return nom_matiere.strip().lower() == "conduite"


def _heures_absence_classe(classe_id, trimestre):
    """
    Heures d'absence (justifiées / non justifiées / total) de TOUS les
    élèves d'une classe pour un trimestre, en 2 requêtes groupées au lieu
    d'une par élève. Le filtrage sur la période se fait après coup en
    Python, avec un vrai parsing de date (jamais une comparaison de texte
    brut, qui donnerait un ordre chronologique faux).
    """
    resultat = {}
    if not trimestre or not trimestre.date_debut or not trimestre.date_fin:
        return resultat

    creneaux = EmploiDuTemps.query.filter_by(classe_id=classe_id).all()
    creneau_par_id = {c.id: c for c in creneaux}
    if not creneau_par_id:
        return resultat

    absences = (
        Assiduite.query.filter(Assiduite.emploi_du_temps_id.in_(list(creneau_par_id.keys())))
        .all()
    )
    for a in absences:
        if not _date_dans_periode(a.date, trimestre.date_debut, trimestre.date_fin):
            continue
        creneau = creneau_par_id.get(a.emploi_du_temps_id)
        if not creneau:
            continue
        d = resultat.setdefault(a.eleve_id, {"justifiees": 0.0, "non_justifiees": 0.0})
        if a.justifiee:
            d["justifiees"] += creneau.duree_heures
        else:
            d["non_justifiees"] += creneau.duree_heures

    for d in resultat.values():
        d["justifiees"] = round(d["justifiees"], 2)
        d["non_justifiees"] = round(d["non_justifiees"], 2)
        d["total"] = round(d["justifiees"] + d["non_justifiees"], 2)
    return resultat


def _calculer_notes_classe_trimestre(classe_id, trimestre_id):
    trimestre = Trimestre.query.get(trimestre_id)

    affectations = Affectation.query.filter_by(classe_id=classe_id, active=True).all()
    # Ordre d'affichage choisi par l'administrateur pour cette classe (voir
    # Paramètres > Matières par classe) : c'est lui qui gouverne l'ordre
    # dans la saisie des notes, les tableaux, les bulletins, les
    # statistiques et les impressions — jamais un ordre global figé.
    affectations = sorted(affectations, key=lambda a: (a.ordre_affichage, a.id))

    eleves = Eleve.query.filter_by(classe_id=classe_id).all()

    # --- Toutes les notes de la classe pour ce trimestre, en 1 requête ---
    notes_par_cle = {}
    affectation_ids = [a.id for a in affectations]
    if affectation_ids:
        notes = Note.query.filter(
            Note.affectation_id.in_(affectation_ids), Note.trimestre_id == trimestre_id
        ).all()
        notes_par_cle = {(n.eleve_id, n.affectation_id): n.valeur for n in notes}

    absences_par_eleve = _heures_absence_classe(classe_id, trimestre)

    # --- Rang par matière : une passe de tri par matière (pas par élève) ---
    rangs_par_matiere = {}
    for aff in affectations:
        valeurs = [(e.id, notes_par_cle.get((e.id, aff.id), 0.0)) for e in eleves]
        valeurs.sort(key=lambda x: x[1], reverse=True)
        rangs, rang_courant, derniere_valeur = {}, 0, None
        for i, (eleve_id, valeur) in enumerate(valeurs):
            if valeur != derniere_valeur:
                rang_courant = i + 1
                derniere_valeur = valeur
            rangs[eleve_id] = rang_courant
        rangs_par_matiere[aff.id] = rangs

    # --- Détail par élève ---
    par_eleve = {}
    for e in eleves:
        absences = absences_par_eleve.get(e.id, {"justifiees": 0.0, "non_justifiees": 0.0, "total": 0.0})
        conduite = note_conduite_auto(absences.get("total", 0.0), absences.get("justifiees", 0.0))

        lignes = []
        for aff in affectations:
            est_conduite = _cle_conduite(aff.matiere.nom)
            moyenne = conduite if est_conduite else round(notes_par_cle.get((e.id, aff.id), 0.0), 2)
            coef = None if est_conduite else aff.coefficient
            moy_coef = None if est_conduite else round(moyenne * coef, 2)
            lignes.append({
                "matiere": aff.matiere.nom,
                "groupe": aff.matiere.groupe,
                "coef": coef,
                "moyenne": moyenne,
                "moy_coef": moy_coef,
                "professeur": aff.professeur.nom_pour_bulletin() if aff.professeur else "—",
                "rang": "" if est_conduite else rangs_par_matiere[aff.id][e.id],
                "non_coefficientee": est_conduite,
            })

        lignes_comptees = [l for l in lignes if not l["non_coefficientee"]]
        total_coef = sum(l["coef"] for l in lignes_comptees)
        total_pondere = sum(l["moy_coef"] for l in lignes_comptees)
        moyenne_trim = round(total_pondere / total_coef, 2) if total_coef else 0.0

        par_eleve[e.id] = {
            "eleve": e,
            "lignes": lignes,
            "absences": absences,
            "conduite": conduite,
            "total_coef": total_coef,
            "total_pondere": round(total_pondere, 2),
            "moyenne": moyenne_trim,
        }

    # --- Classement général de la classe (une seule passe) ---
    classement = sorted(par_eleve.values(), key=lambda r: r["moyenne"], reverse=True)
    rang_courant, derniere_moyenne = 0, None
    for i, ligne in enumerate(classement):
        if ligne["moyenne"] != derniere_moyenne:
            rang_courant = i + 1
            derniere_moyenne = ligne["moyenne"]
        ligne["rang"] = rang_courant
        ligne["rang_libelle"] = libelle_rang(rang_courant, ligne["eleve"].sexe)

    matieres = [
        {"nom": a.matiere.nom, "coef": None if _cle_conduite(a.matiere.nom) else a.coefficient}
        for a in affectations
    ]

    return {"matieres": matieres, "par_eleve": par_eleve, "classement": classement}


def _notes_classe_trimestre(classe_id, trimestre_id):
    """Version mise en cache (le temps d'une requête HTTP) de _calculer_notes_classe_trimestre."""
    cle = f"_notes_classe_trimestre_{classe_id}_{trimestre_id}"
    if hasattr(g, cle):
        return getattr(g, cle)
    donnees = _calculer_notes_classe_trimestre(classe_id, trimestre_id)
    setattr(g, cle, donnees)
    return donnees


# =============================================================================
# API publique — mêmes signatures qu'avant, désormais adossées au moteur
# groupé ci-dessus (donc rapides même avec beaucoup d'élèves).
# =============================================================================
def moyennes_par_matiere(classe_id, trimestre_id):
    """
    Moyenne de la classe pour chaque matière enseignée (moyenne des notes
    des élèves ayant une note saisie ; les élèves sans note ne sont pas
    comptés, pour ne pas fausser la moyenne avec des "0" par défaut).
    Une seule requête groupée pour toutes les notes de la classe, au lieu
    d'une requête par matière.
    """
    affectations = Affectation.query.filter_by(classe_id=classe_id, active=True).all()
    affectations = sorted(affectations, key=lambda a: (a.ordre_affichage, a.id))
    affectation_ids = [a.id for a in affectations]

    notes_par_affectation = {}
    if affectation_ids:
        notes = Note.query.filter(
            Note.affectation_id.in_(affectation_ids), Note.trimestre_id == trimestre_id
        ).all()
        for n in notes:
            notes_par_affectation.setdefault(n.affectation_id, []).append(n.valeur)

    resultats = []
    for aff in affectations:
        valeurs = notes_par_affectation.get(aff.id, [])
        moyenne = round(sum(valeurs) / len(valeurs), 2) if valeurs else None
        resultats.append({
            "matiere": aff.matiere.nom,
            "professeur": aff.professeur.nom_complet() if aff.professeur else "—",
            "coef": aff.coefficient,
            "moyenne_classe": moyenne,
            "nb_notes": len(valeurs),
        })
    return resultats


def moyenne_matiere(eleve_id, affectation_id, trimestre_id):
    """Moyenne /20 d'un élève dans une matière donnée pour un trimestre."""
    note = Note.query.filter_by(
        eleve_id=eleve_id, affectation_id=affectation_id, trimestre_id=trimestre_id
    ).first()
    return round(note.valeur, 2) if note else None


def notes_eleve_trimestre(eleve_id, classe_id, trimestre_id):
    """Notes détaillées d'un élève (voir notes_eleve_trimestre_corrigees, identique)."""
    return notes_eleve_trimestre_corrigees(eleve_id, classe_id, trimestre_id)


def notes_eleve_trimestre_corrigees(eleve_id, classe_id, trimestre_id):
    """
    Notes détaillées d'un élève pour toutes les matières de sa classe (avec
    rang par matière), la ligne "Conduite" étant toujours la valeur
    calculée automatiquement (jamais une saisie manuelle) et exclue du
    calcul de moyenne. Puisée dans le calcul groupé de la classe entière
    (rapide même avec beaucoup d'élèves).
    """
    donnees = _notes_classe_trimestre(classe_id, trimestre_id)
    r = donnees["par_eleve"].get(eleve_id)
    return r["lignes"] if r else []


def moyenne_generale_ponderee(eleve_id, classe_id, trimestre_id):
    """Moyenne générale trimestrielle pondérée (Conduite exclue)."""
    donnees = _notes_classe_trimestre(classe_id, trimestre_id)
    r = donnees["par_eleve"].get(eleve_id)
    return r["moyenne"] if r else 0.0


def classement_dense_rank(classe_id, trimestre_id):
    """
    Classement de tous les élèves d'une classe pour un trimestre (rang
    "ordinaire" : deux 1ers -> le suivant est 3e), triée par moyenne
    décroissante, avec le libellé genré (1er / 1ère).
    """
    return _notes_classe_trimestre(classe_id, trimestre_id)["classement"]


def libelle_rang(rang, sexe):
    """1er / 1ère, 2e, 3e... selon le sexe pour le rang 1."""
    if rang == 1:
        return "1ère" if sexe == "F" else "1er"
    return f"{rang}e"


def rang_eleve(eleve_id, classe_id, trimestre_id):
    """Rang et libellé d'un seul élève dans sa classe pour un trimestre."""
    donnees = _notes_classe_trimestre(classe_id, trimestre_id)
    r = donnees["par_eleve"].get(eleve_id)
    return (r["rang"], r["rang_libelle"]) if r else (None, None)


def resultats_classe(classe_id, trimestre_id):
    """Moyenne générale, min et max de la classe pour un trimestre."""
    classement = classement_dense_rank(classe_id, trimestre_id)
    if not classement:
        return {"moyenne_generale": 0.0, "moyenne_min": 0.0, "moyenne_max": 0.0}
    moyennes = [l["moyenne"] for l in classement]
    return {
        "moyenne_generale": round(sum(moyennes) / len(moyennes), 2),
        "moyenne_min": min(moyennes),
        "moyenne_max": max(moyennes),
    }


def _taux(admis, effectif):
    return round((admis / effectif) * 100, 1) if effectif else 0.0


def taux_reussite_par_sexe(classe_id, trimestre_id):
    """Taux de réussite (moyenne ≥ 10/20) d'une classe, ventilé par sexe."""
    classement = classement_dense_rank(classe_id, trimestre_id)
    resultat = {
        "M": {"effectif": 0, "admis": 0, "taux": 0.0},
        "F": {"effectif": 0, "admis": 0, "taux": 0.0},
    }
    for ligne in classement:
        sexe = ligne["eleve"].sexe
        if sexe not in resultat:
            continue
        resultat[sexe]["effectif"] += 1
        if ligne["moyenne"] >= 10:
            resultat[sexe]["admis"] += 1
    for sexe in resultat:
        resultat[sexe]["taux"] = _taux(resultat[sexe]["admis"], resultat[sexe]["effectif"])
    return resultat


def taux_reussite_ecole(trimestre_id):
    """Taux de réussite sur toute l'école pour un trimestre, ventilé par sexe."""
    effectif_total, admis_total = 0, 0
    par_sexe = {
        "M": {"effectif": 0, "admis": 0, "taux": 0.0},
        "F": {"effectif": 0, "admis": 0, "taux": 0.0},
    }
    # On ne parcourt que les classes de la MÊME année scolaire que ce
    # trimestre : sinon, avec plusieurs années archivées, on recalculerait
    # inutilement le classement de centaines de classes hors sujet.
    trimestre = Trimestre.query.get(trimestre_id)
    classes = Classe.query.filter_by(annee_scolaire_id=trimestre.annee_scolaire_id).all() if trimestre else []
    for classe in classes:
        for ligne in classement_dense_rank(classe.id, trimestre_id):
            effectif_total += 1
            sexe = ligne["eleve"].sexe
            if sexe in par_sexe:
                par_sexe[sexe]["effectif"] += 1
            if ligne["moyenne"] >= 10:
                admis_total += 1
                if sexe in par_sexe:
                    par_sexe[sexe]["admis"] += 1
    for sexe in par_sexe:
        par_sexe[sexe]["taux"] = _taux(par_sexe[sexe]["admis"], par_sexe[sexe]["effectif"])
    return {
        "effectif": effectif_total, "admis": admis_total,
        "taux": _taux(admis_total, effectif_total),
        "par_sexe": par_sexe,
    }


def taux_reussite_annuel_ecole(annee_scolaire):
    """Taux de réussite annuel sur toute l'école, ventilé par sexe."""
    effectif_total, admis_total = 0, 0
    par_sexe = {
        "M": {"effectif": 0, "admis": 0, "taux": 0.0},
        "F": {"effectif": 0, "admis": 0, "taux": 0.0},
    }
    # Idem : uniquement les classes de cette année scolaire précise.
    annee = AnneeScolaire.query.filter_by(libelle=annee_scolaire).first()
    classes = Classe.query.filter_by(annee_scolaire_id=annee.id).all() if annee else []
    for classe in classes:
        for ligne in classement_annuel(classe.id, annee_scolaire):
            effectif_total += 1
            sexe = ligne["eleve"].sexe
            if sexe in par_sexe:
                par_sexe[sexe]["effectif"] += 1
            if ligne["moyenne_annuelle"] >= 10:
                admis_total += 1
                if sexe in par_sexe:
                    par_sexe[sexe]["admis"] += 1
    for sexe in par_sexe:
        par_sexe[sexe]["taux"] = _taux(par_sexe[sexe]["admis"], par_sexe[sexe]["effectif"])
    return {
        "effectif": effectif_total, "admis": admis_total,
        "taux": _taux(admis_total, effectif_total),
        "par_sexe": par_sexe,
    }


def moyenne_annuelle(eleve_id, classe_id, moy_t1, moy_t2, moy_t3):
    """
    Moyenne générale annuelle (calculée au T3), selon la formule officielle :
        (T1 × 1 + T2 × 2 + T3 × 2) / 5
    """
    return round((moy_t1 * 1 + moy_t2 * 2 + moy_t3 * 2) / 5, 2)


def trimestre_par_numero(numero, annee_scolaire):
    """Retrouve le trimestre 1, 2 ou 3 d'une année scolaire donnée."""
    cle = f"_trimestre_{numero}_{annee_scolaire}"
    if hasattr(g, cle):
        return getattr(g, cle)
    trimestre = Trimestre.query.filter_by(numero=numero, annee_scolaire=annee_scolaire).first()
    setattr(g, cle, trimestre)
    return trimestre


def moyennes_des_trois_trimestres(eleve_id, classe_id, annee_scolaire):
    """Moyennes générales pondérées des trimestres 1, 2 et 3 pour un élève."""
    resultat = {}
    for numero in (1, 2, 3):
        trimestre = trimestre_par_numero(numero, annee_scolaire)
        resultat[numero] = (
            moyenne_generale_ponderee(eleve_id, classe_id, trimestre.id) if trimestre else 0.0
        )
    return resultat


def libelle_rang_annuel(rang, sexe):
    """Libellé du rang annuel, au format utilisé dans le bulletin de référence (ex: 4iemes)."""
    if rang == 1:
        return "1ère" if sexe == "F" else "1er"
    return f"{rang}iemes"


def classement_annuel(classe_id, annee_scolaire):
    """
    Classement de fin d'année : moyenne annuelle de chaque élève de la
    classe. S'appuie sur classement_dense_rank (mis en cache par
    trimestre) au lieu de recalculer la moyenne de chaque élève un par
    un — 3 volées de requêtes groupées (une par trimestre) au lieu de
    3 x (nombre d'élèves).
    """
    cle = f"_classement_annuel_{classe_id}_{annee_scolaire}"
    if hasattr(g, cle):
        return getattr(g, cle)

    moys_par_eleve = {}
    for numero in (1, 2, 3):
        trimestre = trimestre_par_numero(numero, annee_scolaire)
        if not trimestre:
            continue
        for ligne in classement_dense_rank(classe_id, trimestre.id):
            moys_par_eleve.setdefault(ligne["eleve"].id, {})[numero] = ligne["moyenne"]

    eleves = Eleve.query.filter_by(classe_id=classe_id).all()
    lignes = []
    for e in eleves:
        moys = moys_par_eleve.get(e.id, {})
        m1, m2, m3 = moys.get(1, 0.0), moys.get(2, 0.0), moys.get(3, 0.0)
        moy_annuelle = moyenne_annuelle(e.id, classe_id, m1, m2, m3)
        lignes.append({"eleve": e, "moyenne_annuelle": moy_annuelle})

    lignes.sort(key=lambda x: x["moyenne_annuelle"], reverse=True)
    rang_courant, derniere_moyenne = 0, None
    for i, ligne in enumerate(lignes):
        if ligne["moyenne_annuelle"] != derniere_moyenne:
            rang_courant = i + 1
            derniere_moyenne = ligne["moyenne_annuelle"]
        ligne["rang"] = rang_courant
        ligne["rang_libelle"] = libelle_rang_annuel(rang_courant, ligne["eleve"].sexe)

    setattr(g, cle, lignes)
    return lignes


def rang_annuel_eleve(eleve_id, classe_id, annee_scolaire):
    """Rang annuel et libellé d'un seul élève dans sa classe."""
    for ligne in classement_annuel(classe_id, annee_scolaire):
        if ligne["eleve"].id == eleve_id:
            return ligne["rang"], ligne["rang_libelle"]
    return None, None


def heures_absence(eleve_id, trimestre_debut, trimestre_fin):
    """
    Total des heures d'absence (justifiées / non justifiées) d'UN élève
    sur une période donnée. Utilisée pour un élève isolé (hors du
    contexte "classe entière" mis en cache) — reste une requête directe,
    peu coûteuse pour un seul élève. Le filtrage sur la période se fait
    en Python avec un vrai parsing de date (voir _date_dans_periode).
    """
    absences = Assiduite.query.filter_by(eleve_id=eleve_id).all()
    absences = [a for a in absences if _date_dans_periode(a.date, trimestre_debut, trimestre_fin)]
    justifiees = sum(a.creneau.duree_heures for a in absences if a.justifiee)
    non_justifiees = sum(a.creneau.duree_heures for a in absences if not a.justifiee)
    return {
        "justifiees": round(justifiees, 2),
        "non_justifiees": round(non_justifiees, 2),
        "total": round(justifiees + non_justifiees, 2),
    }


def note_conduite_auto(heures_absence_total, heures_justifiees):
    """
    Calcul automatique de la conduite sur 16 (aucune saisie manuelle) :
        conduite = 16 - ((heures d'absence - heures justifiées) / 3)
    Toujours borné entre 0 et 16 (contrainte système).
    """
    heures_non_justifiees = heures_absence_total - heures_justifiees
    note = 16 - (heures_non_justifiees / 3)
    return max(0, min(16, round(note, 2)))


def fiche_verification_moyennes(classe_id, trimestre_id):
    """
    Données de la fiche de vérification des moyennes trimestrielles :
    toutes les matières de la classe en colonnes, et pour chaque élève
    (trié par rang) sa moyenne et sa moyenne*coef dans chaque matière,
    son total de points, sa moyenne trimestrielle et son rang.
    """
    donnees = _notes_classe_trimestre(classe_id, trimestre_id)
    lignes_eleves = []
    for ligne_classement in donnees["classement"]:
        notes_par_matiere = {n["matiere"]: n for n in ligne_classement["lignes"]}
        lignes_eleves.append({
            "eleve": ligne_classement["eleve"],
            "notes_par_matiere": notes_par_matiere,
            "total_coef": ligne_classement["total_coef"],
            "total_pondere": ligne_classement["total_pondere"],
            "moyenne_trimestrielle": ligne_classement["moyenne"],
            "rang": ligne_classement["rang"],
            "rang_libelle": ligne_classement["rang_libelle"],
        })
    return {"matieres": donnees["matieres"], "eleves": lignes_eleves}


def fiche_verification_moyenne_annuelle(classe_id, annee_scolaire):
    """
    Données de la fiche de vérification de la moyenne générale annuelle :
    pour chaque élève (trié par rang annuel), le rappel des moyennes des
    3 trimestres, la moyenne générale annuelle et le rang annuel.
    """
    moys_par_eleve = {}
    for numero in (1, 2, 3):
        trimestre = trimestre_par_numero(numero, annee_scolaire)
        if not trimestre:
            continue
        for ligne in classement_dense_rank(classe_id, trimestre.id):
            moys_par_eleve.setdefault(ligne["eleve"].id, {})[numero] = ligne["moyenne"]

    lignes_eleves = []
    for ligne in classement_annuel(classe_id, annee_scolaire):
        eleve = ligne["eleve"]
        moys = moys_par_eleve.get(eleve.id, {})
        lignes_eleves.append({
            "eleve": eleve,
            "moy_t1": moys.get(1, 0.0), "moy_t2": moys.get(2, 0.0), "moy_t3": moys.get(3, 0.0),
            "moyenne_annuelle": ligne["moyenne_annuelle"],
            "rang": ligne["rang"],
            "rang_libelle": ligne["rang_libelle"],
        })
    return {"eleves": lignes_eleves}


def sanctions_et_distinctions(moyenne_trimestrielle, note_conduite):
    """Coche automatiquement les cases selon les seuils du cahier des charges."""
    return {
        "avertissement_travail": moyenne_trimestrielle <= 9,
        "blame_travail": moyenne_trimestrielle <= 6,
        "avertissement_conduite": note_conduite <= 10,
        "blame_conduite": note_conduite <= 8,
    }
