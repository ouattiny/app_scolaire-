(function () {
  "use strict";

  const API_BASE = "/api";
  const CLES = {
    acces: "view_jeton_acces",
    rafraichissement: "view_jeton_rafraichissement",
    expireA: "view_jeton_expire_a",
    utilisateur: "view_utilisateur",
    fileAttente: "view_file_attente",
  };

  // -------------------------------- Stockage local -------------------------------
  function lireStock(cle, defaut) {
    try {
      const brut = localStorage.getItem(cle);
      return brut ? JSON.parse(brut) : defaut;
    } catch (e) { return defaut; }
  }
  function ecrireStock(cle, valeur) { localStorage.setItem(cle, JSON.stringify(valeur)); }
  function effacerStock(cle) { localStorage.removeItem(cle); }

  function toast(message, type) {
    const zone = document.getElementById("zone-toast");
    const el = document.createElement("div");
    el.className = "toast" + (type ? " toast-" + type : "");
    el.textContent = message;
    zone.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  function echapper(texte) {
    const d = document.createElement("div");
    d.textContent = texte == null ? "" : String(texte);
    return d.innerHTML;
  }

  // ----------------------------------- Session ------------------------------------
  function connecte() { return !!lireStock(CLES.acces, null); }

  function enregistrerSession(donnees) {
    ecrireStock(CLES.acces, donnees.jeton_acces);
    ecrireStock(CLES.rafraichissement, donnees.jeton_rafraichissement);
    ecrireStock(CLES.expireA, Date.now() + donnees.expire_dans * 1000);
    if (donnees.utilisateur) ecrireStock(CLES.utilisateur, donnees.utilisateur);
  }

  function viderSession() {
    effacerStock(CLES.acces); effacerStock(CLES.rafraichissement);
    effacerStock(CLES.expireA); effacerStock(CLES.utilisateur);
  }

  // ----------------------------- File d'attente hors-ligne -------------------------
  // Copie TEMPORAIRE uniquement : dès que la connexion revient, chaque envoi
  // est rejoué contre le serveur, qui reste la seule source qui fait foi
  // (section 19 du cahier des charges — jamais de double source de vérité).
  // Rejouer une note ou un pointage déjà enregistré ne crée pas de doublon :
  // les deux endpoints /api/notes et /api/pointages fonctionnent par
  // remplacement (même élève + même créneau/trimestre = mise à jour, jamais
  // une nouvelle ligne), donc un renvoi accidentel est sans risque.
  function fileAttente() { return lireStock(CLES.fileAttente, []); }
  function ajouterFileAttente(entree) {
    const file = fileAttente();
    entree.id = "env_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
    file.push(entree);
    ecrireStock(CLES.fileAttente, file);
    majBandeauHorsLigne();
  }
  function retirerFileAttente(id) {
    ecrireStock(CLES.fileAttente, fileAttente().filter((e) => e.id !== id));
    majBandeauHorsLigne();
  }

  async function traiterFileAttente() {
    if (!navigator.onLine) return;
    for (const entree of fileAttente()) {
      try {
        await requeteApi(entree.chemin, { method: entree.methode, corps: entree.corps }, false);
        retirerFileAttente(entree.id);
        toast("Synchronisé : " + entree.libelle, "succes");
      } catch (e) {
        break; // réseau toujours indisponible ou erreur serveur : on réessaiera au prochain passage
      }
    }
  }

  function majBandeauHorsLigne() {
    const bandeau = document.getElementById("bandeau-hors-ligne");
    if (!bandeau) return;
    const enAttente = fileAttente().length;
    if (!navigator.onLine) {
      bandeau.hidden = false;
      bandeau.textContent = "Hors connexion";
    } else if (enAttente > 0) {
      bandeau.hidden = false;
      bandeau.textContent = enAttente + " en attente de synchronisation";
    } else {
      bandeau.hidden = true;
    }
  }

  window.addEventListener("online", () => { majBandeauHorsLigne(); traiterFileAttente(); });
  window.addEventListener("offline", majBandeauHorsLigne);

  // ------------------------------------ Appels API ----------------------------------
  async function rafraichirJeton() {
    const rafraichissement = lireStock(CLES.rafraichissement, null);
    if (!rafraichissement) throw new Error("pas_de_jeton");
    const reponse = await fetch(API_BASE + "/auth/refresh", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ jeton_rafraichissement: rafraichissement }),
    });
    if (!reponse.ok) throw new Error("rafraichissement_echoue");
    enregistrerSession(await reponse.json());
  }

  /**
   * `corpsMisEnFile` (3e argument) : si true, une requête qui échoue par
   * absence de réseau lève { horsLigne: true } au lieu d'une Error, pour
   * que l'écran appelant puisse la mettre en file d'attente locale plutôt
   * que d'afficher une erreur définitive — réservé aux écrans notes/pointage.
   */
  async function requeteApi(chemin, options, corpsMisEnFile) {
    options = options || {};
    const executer = async () => {
      const entetes = { "Content-Type": "application/json" };
      const jeton = lireStock(CLES.acces, null);
      if (jeton) entetes["Authorization"] = "Bearer " + jeton;
      return fetch(API_BASE + chemin, {
        method: options.method || "GET",
        headers: entetes,
        body: options.corps !== undefined ? JSON.stringify(options.corps) : undefined,
      });
    };

    let reponse;
    try {
      reponse = await executer();
    } catch (erreurReseau) {
      if (corpsMisEnFile) throw { horsLigne: true };
      throw new Error("Connexion au serveur impossible. Vérifiez votre connexion.");
    }

    if (reponse.status === 401 && lireStock(CLES.rafraichissement, null)) {
      try {
        await rafraichirJeton();
        reponse = await executer();
      } catch (e) {
        viderSession();
        afficherEcranConnexion();
        throw new Error("Session expirée, reconnectez-vous.");
      }
    }

    if (reponse.status === 401) {
      viderSession();
      afficherEcranConnexion();
      throw new Error("Session expirée, reconnectez-vous.");
    }

    let donnees = null;
    try { donnees = await reponse.json(); } catch (e) { donnees = null; }

    if (!reponse.ok) {
      throw new Error((donnees && donnees.erreur) || "Une erreur est survenue.");
    }
    return donnees;
  }

  // -------------------------------- Installation PWA -------------------------------
  // Chrome (et navigateurs récents en général) ne proposent plus
  // l'installation automatiquement, même quand tous les critères
  // techniques sont réunis (manifest, service worker, HTTPS) — il capture
  // l'événement `beforeinstallprompt` et attend qu'on déclenche nous-mêmes
  // `prompt()` depuis un bouton visible. Sans ce code, l'appli restait
  // installable "en théorie" mais rien ne le proposait jamais à l'écran.
  let evenementInstallation = null;

  function appliDejaInstallee() {
    return window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
  }

  window.addEventListener("beforeinstallprompt", (evenement) => {
    evenement.preventDefault();
    evenementInstallation = evenement;
    if (!appliDejaInstallee()) document.getElementById("bandeau-installation").hidden = false;
    // Si l'utilisateur est déjà sur l'écran Profil au moment où le
    // navigateur envoie (parfois avec retard) cet événement, on
    // rafraîchit immédiatement le bouton d'installation persistant —
    // sans ça, il resterait affiché dans son état "indisponible" tant
    // que l'utilisateur ne quitte pas puis ne revient pas sur Profil.
    if (ecranActuel === "profil") ecrans.profil();
  });

  window.addEventListener("appinstalled", () => {
    document.getElementById("bandeau-installation").hidden = true;
    evenementInstallation = null;
  });

  document.getElementById("bouton-installer").addEventListener("click", async () => {
    document.getElementById("bandeau-installation").hidden = true;
    if (!evenementInstallation) return;
    evenementInstallation.prompt();
    await evenementInstallation.userChoice;
    evenementInstallation = null;
  });

  document.getElementById("bouton-ignorer-install").addEventListener("click", () => {
    document.getElementById("bandeau-installation").hidden = true;
  });

  // Bouton d'installation persistant, affiché dans l'écran Profil (voir
  // ecrans.profil plus bas) : contrairement au bandeau ci-dessus — qui
  // n'apparaît qu'une fois, à la volée, et disparaît dès qu'il est
  // ignoré ou que l'événement `beforeinstallprompt` a déjà été consommé
  // — ce bouton reste accessible à tout moment depuis le profil. Sur
  // iOS/Safari, qui ne déclenche jamais `beforeinstallprompt`, il
  // affiche les étapes manuelles au lieu de rester inactif.
  function estIOS() {
    return /iphone|ipad|ipod/i.test(navigator.userAgent) && !window.MSStream;
  }

  // Firefox (mobile et desktop) ne déclenche jamais `beforeinstallprompt`
  // — ce n'est pas une question de timing comme pour Chrome/Edge, c'est
  // définitif pour ce navigateur : inutile de proposer de "réessayer",
  // il faut directement indiquer le chemin manuel via son propre menu.
  function estFirefox() {
    return /firefox|fxios/i.test(navigator.userAgent);
  }

  function etatInstallationPWA() {
    if (appliDejaInstallee()) return "installee";
    if (evenementInstallation) return "disponible";
    if (estIOS()) return "ios";
    if (estFirefox()) return "manuel";
    return "indisponible";
  }

  function texteInstructionsManuelles(etat) {
    if (etat === "ios") {
      return "Sur iPhone/iPad : appuie sur <strong>Partager</strong> (icône carrée avec une flèche, dans Safari) " +
        "puis choisis <strong>« Sur l'écran d'accueil »</strong>.";
    }
    if (etat === "manuel") {
      return "Ouvre le menu de ton navigateur (généralement <strong>≡</strong> ou <strong>⋮</strong>) " +
        "puis choisis <strong>« Installer l'application »</strong> ou <strong>« Ajouter à l'écran d'accueil »</strong>.";
    }
    return "";
  }

  async function gererClicInstallationProfil() {
    const zoneInstructions = document.getElementById("instructions-installation-manuelle");
    if (evenementInstallation) {
      evenementInstallation.prompt();
      await evenementInstallation.userChoice;
      evenementInstallation = null;
      ecrans.profil();
      return;
    }
    const etat = etatInstallationPWA();
    if (etat === "ios" || etat === "manuel") {
      if (zoneInstructions) zoneInstructions.hidden = !zoneInstructions.hidden;
      return;
    }
    // Seul cas restant : navigateur de la famille Chrome/Edge qui n'a
    // pas encore envoyé `beforeinstallprompt` (site visité pour la toute
    // première fois il y a quelques secondes à peine, ou critères
    // d'installabilité pas encore réévalués) — ici, "réessayer" est une
    // vraie solution : l'événement arrivera de lui-même sous peu et le
    // bouton se mettra à jour tout seul (voir écouteur plus haut).
    toast("Installation indisponible pour l'instant sur ce navigateur — réessaie dans quelques instants, ou utilise le menu du navigateur (⋮ ou Partager).");
  }

  // ------------------------------------ Connexion -----------------------------------
  const formulaireConnexion = document.getElementById("formulaire-connexion");
  formulaireConnexion.addEventListener("submit", async (evenement) => {
    evenement.preventDefault();
    const bouton = document.getElementById("bouton-connexion");
    const erreurEl = document.getElementById("erreur-connexion");
    erreurEl.hidden = true;
    bouton.disabled = true;
    bouton.textContent = "Connexion…";

    const identifiant = document.getElementById("champ-identifiant").value.trim();
    const motDePasse = document.getElementById("champ-mot-de-passe").value;
    const appareil = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "Mobile";

    try {
      const reponse = await fetch(API_BASE + "/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ identifiant, mot_de_passe: motDePasse, appareil }),
      });
      const donnees = await reponse.json().catch(() => ({}));
      if (!reponse.ok) {
        erreurEl.textContent = donnees.erreur || "Connexion impossible.";
        erreurEl.hidden = false;
        return;
      }
      enregistrerSession(donnees);
      demarrerApp();
    } catch (e) {
      erreurEl.textContent = "Connexion au serveur impossible. Vérifiez votre connexion.";
      erreurEl.hidden = false;
    } finally {
      bouton.disabled = false;
      bouton.textContent = "Se connecter";
    }
  });

  function afficherEcranConnexion() {
    document.getElementById("ecran-connexion").hidden = false;
    document.getElementById("app").hidden = true;
  }

  // ---------------------------------- Coquille de l'app -------------------------------
  let profil = null; // rempli par /api/me au démarrage — jamais mis en cache d'une session à l'autre

  async function demarrerApp() {
    document.getElementById("ecran-connexion").hidden = true;
    document.getElementById("app").hidden = false;
    try {
      profil = await requeteApi("/me");
    } catch (e) {
      toast(e.message, "erreur");
      return;
    }
    document.getElementById("bouton-profil").textContent = (profil.nom || "?").slice(0, 1).toUpperCase();
    majBandeauHorsLigne();
    traiterFileAttente();
    aller("accueil");
  }

  document.getElementById("bouton-profil").addEventListener("click", () => aller("profil"));
  document.querySelectorAll(".onglet").forEach((bouton) => {
    bouton.addEventListener("click", () => aller(bouton.dataset.ecran));
  });

  function marquerOngletActif(nom) {
    document.querySelectorAll(".onglet").forEach((b) => b.classList.toggle("actif", b.dataset.ecran === nom));
  }

  // -------------------------------------- Routeur -------------------------------------
  const ecrans = {}; // nom -> fonction() qui rend l'écran dans #contenu
  let ecranActuel = null;
  function aller(nom) {
    ecranActuel = nom;
    marquerOngletActif(nom);
    const rendu = ecrans[nom];
    if (rendu) rendu();
  }
  const contenu = () => document.getElementById("contenu");

  function etatVide(texte) {
    return '<div class="etat-vide"><svg viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h10"/></svg><p>' + echapper(texte) + "</p></div>";
  }
  function etatErreur(texte) {
    return '<div class="etat-vide"><svg viewBox="0 0 24 24"><path d="M12 8v5M12 16h.01M4 12a8 8 0 1 1 16 0 8 8 0 0 1-16 0"/></svg><p>' + echapper(texte) + "</p></div>";
  }

  // ------------------------------------- Accueil --------------------------------------
  ecrans.accueil = function () {
    const nbMatieres = (profil.affectations || []).length;
    contenu().innerHTML =
      '<h2 class="titre-ecran">Bonjour ' + echapper((profil.nom || "").split(" ")[0] || "") + "</h2>" +
      '<p class="sous-titre-ecran">' + nbMatieres + " matière(s) affectée(s) cette année</p>" +
      '<div class="grille-actions">' +
      actionRapide("classes", "Mes classes", "M4 5h16M4 12h16M4 19h10") +
      actionRapide("pointage", "Pointage du jour", "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17ZM12 7v5l3.2 2") +
      "</div>";
    contenu().querySelectorAll("[data-aller]").forEach((el) => el.addEventListener("click", () => aller(el.dataset.aller)));
  };

  function actionRapide(cible, libelle, chemin) {
    return '<button class="action-rapide" data-aller="' + cible + '">' +
      '<svg viewBox="0 0 24 24"><path d="' + chemin + '"/></svg><span>' + echapper(libelle) + "</span></button>";
  }

  // ------------------------------------- Mes classes -----------------------------------
  ecrans.classes = async function () {
    contenu().innerHTML = '<h2 class="titre-ecran">Mes classes</h2><div class="etat-chargement">Chargement…</div>';
    let classes;
    try { classes = await requeteApi("/classes"); }
    catch (e) { contenu().innerHTML = '<h2 class="titre-ecran">Mes classes</h2>' + etatErreur(e.message); return; }

    if (!classes.length) {
      contenu().innerHTML = '<h2 class="titre-ecran">Mes classes</h2>' + etatVide("Aucune classe ne vous est affectée pour l'instant.");
      return;
    }

    contenu().innerHTML = '<h2 class="titre-ecran">Mes classes</h2>' + classes.map((c) =>
      '<div class="carte"><div class="ligne-carte-titre">' + echapper(c.nom) + "</div>" +
      '<div class="ligne-carte-sous">' + c.effectif + " élève(s)</div>" +
      '<div style="margin-top:10px; display:flex; flex-wrap:wrap; gap:6px;">' +
      c.matieres.map((m) =>
        '<button class="chip chip-vert" style="border:none;" data-affectation="' + m.affectation_id +
        '" data-classe-nom="' + echapper(c.nom) + '" data-matiere-nom="' + echapper(m.matiere_nom) + '">' +
        echapper(m.matiere_nom) + "</button>"
      ).join("") + "</div></div>"
    ).join("");

    contenu().querySelectorAll("[data-affectation]").forEach((chip) => {
      chip.addEventListener("click", () => choisirTrimestrePourNotes({
        affectationId: chip.dataset.affectation, classeNom: chip.dataset.classeNom, matiereNom: chip.dataset.matiereNom,
      }));
    });
  };

  // ------------------------------ Sélection du trimestre (notes) -----------------------
  async function choisirTrimestrePourNotes(ctx) {
    contenu().innerHTML = '<button class="lien-retour" id="retour-classes">← Mes classes</button>' +
      '<h2 class="titre-ecran">' + echapper(ctx.matiereNom) + '</h2><p class="sous-titre-ecran">' + echapper(ctx.classeNom) + "</p>" +
      '<div class="etat-chargement">Chargement des trimestres…</div>';
    document.getElementById("retour-classes").addEventListener("click", () => aller("classes"));

    let trimestres;
    try { trimestres = await requeteApi("/trimestres"); }
    catch (e) { contenu().querySelector(".etat-chargement").outerHTML = etatErreur(e.message); return; }

    if (!trimestres.length) {
      contenu().querySelector(".etat-chargement").outerHTML = etatVide("Aucun trimestre configuré pour l'année active.");
      return;
    }

    contenu().querySelector(".etat-chargement").outerHTML = trimestres.map((t) =>
      '<div class="carte carte-tactile" data-trimestre="' + t.id + '"><div class="ligne-carte">' +
      '<span class="ligne-carte-titre">' + echapper(t.libelle) + "</span><span>›</span></div></div>"
    ).join("");

    contenu().querySelectorAll("[data-trimestre]").forEach((carte) => {
      const t = trimestres.find((x) => String(x.id) === carte.dataset.trimestre);
      carte.addEventListener("click", () => ecranSaisieNotes({
        affectationId: ctx.affectationId, trimestreId: carte.dataset.trimestre,
        classeNom: ctx.classeNom, matiereNom: ctx.matiereNom, trimestreLibelle: t.libelle,
      }));
    });
  }

  // ----------------------------------- Saisie des notes --------------------------------
  async function ecranSaisieNotes(ctx) {
    contenu().innerHTML = '<button class="lien-retour" id="retour-trimestre">← Mes classes</button>' +
      '<h2 class="titre-ecran">' + echapper(ctx.matiereNom) + "</h2>" +
      '<p class="sous-titre-ecran">' + echapper(ctx.classeNom) + " · " + echapper(ctx.trimestreLibelle) + "</p>" +
      '<div class="etat-chargement">Chargement des élèves…</div>';
    document.getElementById("retour-trimestre").addEventListener("click", () => aller("classes"));

    let eleves;
    try { eleves = await requeteApi("/notes?affectation_id=" + ctx.affectationId + "&trimestre_id=" + ctx.trimestreId); }
    catch (e) { contenu().querySelector(".etat-chargement").outerHTML = etatErreur(e.message); return; }

    contenu().querySelector(".etat-chargement").outerHTML =
      barreProgresNotes(eleves) +
      '<div class="carte">' + eleves.map((e) => ligneEleveNote(e)).join("") + "</div>" +
      '<div class="barre-enregistrer"><button class="bouton-principal" id="bouton-enregistrer-notes">Enregistrer les notes</button></div>';

    function majProgres() {
      const saisis = contenu().querySelectorAll(".valeur-note:not(.vide)").length;
      const anneauEl = contenu().querySelector(".anneau");
      const texteEl = contenu().querySelector(".anneau-texte");
      if (anneauEl) anneauEl.style.setProperty("--valeur", eleves.length ? Math.round((saisis / eleves.length) * 100) : 0);
      if (texteEl) texteEl.textContent = saisis + "/" + eleves.length;
    }

    contenu().querySelectorAll(".eleve-note[data-eleve]").forEach((ligne) => {
      const champ = ligne.querySelector(".valeur-note");
      function definir(valeur) {
        if (valeur === "" || valeur === null || isNaN(valeur)) {
          champ.value = ""; champ.dataset.valeur = ""; champ.classList.add("vide");
        } else {
          valeur = Math.max(0, Math.min(20, valeur));
          champ.value = valeur; champ.dataset.valeur = valeur; champ.classList.remove("vide");
        }
        champ.classList.remove("erreur");
        majProgres();
      }
      ligne.querySelector('[data-pas="-1"]').addEventListener("click", () => definir((parseFloat(champ.dataset.valeur) || 0) - 1));
      ligne.querySelector('[data-pas="1"]').addEventListener("click", () => definir((parseFloat(champ.dataset.valeur) || 0) + 1));
      champ.addEventListener("input", () => {
        const brut = champ.value.replace(",", ".").trim();
        if (brut === "") { definir(null); return; }
        definir(parseFloat(brut));
      });
      ligne.querySelectorAll(".puce-rapide").forEach((puce) => {
        puce.addEventListener("click", () => definir(parseFloat(puce.dataset.valeur)));
      });
    });

    document.getElementById("bouton-enregistrer-notes").addEventListener("click", async () => {
      const bouton = document.getElementById("bouton-enregistrer-notes");
      bouton.disabled = true;
      bouton.textContent = "Enregistrement…";

      const lignes = [];
      contenu().querySelectorAll(".eleve-note[data-eleve]").forEach((ligne) => {
        const champ = ligne.querySelector(".valeur-note");
        if (champ.dataset.valeur !== "" && champ.dataset.valeur !== undefined) {
          lignes.push({ eleve_id: parseInt(ligne.dataset.eleve, 10), valeur: parseFloat(champ.dataset.valeur) });
        }
      });
      const corps = { affectation_id: parseInt(ctx.affectationId, 10), trimestre_id: parseInt(ctx.trimestreId, 10), notes: lignes };

      try {
        const resultat = await requeteApi("/notes", { method: "POST", corps }, true);
        contenu().querySelectorAll(".valeur-note").forEach((c) => c.classList.remove("erreur"));
        const enErreur = (resultat.resultats || []).filter((r) => r.statut === "erreur");
        enErreur.forEach((r) => {
          const ligne = contenu().querySelector('.eleve-note[data-eleve="' + r.eleve_id + '"]');
          if (ligne) ligne.querySelector(".valeur-note").classList.add("erreur");
        });
        toast(enErreur.length ? enErreur.length + " note(s) refusée(s), voir en rouge" : "Notes enregistrées", enErreur.length ? "erreur" : "succes");
      } catch (e) {
        if (e && e.horsLigne) {
          ajouterFileAttente({ chemin: "/notes", methode: "POST", corps, libelle: "Notes " + ctx.matiereNom + " — " + ctx.classeNom });
          toast("Pas de connexion : notes conservées, envoi automatique dès le retour du réseau.", "attente");
        } else {
          toast(e.message || "Échec de l'enregistrement.", "erreur");
        }
      } finally {
        bouton.disabled = false;
        bouton.textContent = "Enregistrer les notes";
      }
    });
  }

  function barreProgresNotes(eleves) {
    const saisis = eleves.filter((e) => e.note !== null && e.note !== undefined).length;
    const pourcentage = eleves.length ? Math.round((saisis / eleves.length) * 100) : 0;
    return '<div class="barre-progres-notes"><div class="anneau" style="--valeur:' + pourcentage + '"></div>' +
      '<div class="anneau-texte">' + saisis + "/" + eleves.length + "</div>" +
      '<div><div style="font-weight:600; font-size:13.5px;">Notes saisies</div>' +
      '<div style="color:var(--texte-att); font-size:12px;">Touchez une valeur pour la modifier</div></div></div>';
  }

  function ligneEleveNote(e) {
    const vide = e.note === null || e.note === undefined;
    return '<div class="eleve-note" data-eleve="' + e.eleve_id + '">' +
      '<div class="eleve-nom">' + echapper(e.nom) + "<small>" + echapper(e.prenoms) + "</small></div>" +
      "<div>" +
      '<div class="stepper-note">' +
      '<button class="stepper-bouton" type="button" data-pas="-1">−</button>' +
      '<input class="valeur-note' + (vide ? " vide" : "") + '" data-valeur="' + (vide ? "" : e.note) +
      '" inputmode="decimal" value="' + (vide ? "" : e.note) + '" placeholder="—">' +
      '<button class="stepper-bouton" type="button" data-pas="1">+</button>' +
      "</div>" +
      '<div class="puces-rapides">' +
      [0, 10, 12, 15, 18, 20].map((v) => '<button type="button" class="puce-rapide" data-valeur="' + v + '">' + v + "</button>").join("") +
      "</div></div></div>";
  }

  // ------------------------------------- Pointage --------------------------------------
  ecrans.pointage = async function () {
    contenu().innerHTML = '<h2 class="titre-ecran">Pointage du jour</h2><div class="etat-chargement">Chargement…</div>';
    let donnees;
    try { donnees = await requeteApi("/emploi-du-temps"); }
    catch (e) { contenu().innerHTML = '<h2 class="titre-ecran">Pointage du jour</h2>' + etatErreur(e.message); return; }

    if (!donnees.creneaux.length) {
      contenu().innerHTML = '<h2 class="titre-ecran">Pointage du jour</h2>' +
        '<p class="sous-titre-ecran">' + echapper(donnees.jour) + " " + echapper(donnees.date) + "</p>" +
        etatVide("Aucun créneau prévu aujourd'hui.");
      return;
    }

    contenu().innerHTML = '<h2 class="titre-ecran">Pointage du jour</h2>' +
      '<p class="sous-titre-ecran">' + echapper(donnees.jour) + " " + echapper(donnees.date) + "</p>" +
      donnees.creneaux.map((c) =>
        '<div class="carte carte-tactile" data-creneau="' + c.emploi_du_temps_id +
        '" data-classe-nom="' + echapper(c.classe_nom) + '" data-matiere-nom="' + echapper(c.matiere_nom) + '">' +
        '<div class="ligne-carte"><div><div class="ligne-carte-titre">' + echapper(c.classe_nom) + " · " + echapper(c.matiere_nom) + "</div>" +
        '<div class="ligne-carte-sous">' + c.heure_debut + " – " + c.heure_fin + "</div></div>" +
        '<span class="chip ' + (c.deja_pointe ? "chip-vert" : "chip-neutre") + '">' + (c.deja_pointe ? "Pointé" : "À pointer") + "</span>" +
        "</div></div>"
      ).join("");

    contenu().querySelectorAll("[data-creneau]").forEach((carte) => {
      carte.addEventListener("click", () => ecranPointerCreneau({
        emploiDuTempsId: carte.dataset.creneau, date: donnees.date,
        classeNom: carte.dataset.classeNom, matiereNom: carte.dataset.matiereNom,
      }));
    });
  };

  async function ecranPointerCreneau(ctx) {
    contenu().innerHTML = '<button class="lien-retour" id="retour-pointage">← Pointage</button>' +
      '<h2 class="titre-ecran">' + echapper(ctx.classeNom) + " · " + echapper(ctx.matiereNom) + "</h2>" +
      '<p class="sous-titre-ecran">' + echapper(ctx.date) + '</p><div class="etat-chargement">Chargement…</div>';
    document.getElementById("retour-pointage").addEventListener("click", () => aller("pointage"));

    let eleves;
    try { eleves = await requeteApi("/pointages?emploi_du_temps_id=" + ctx.emploiDuTempsId + "&date=" + encodeURIComponent(ctx.date)); }
    catch (e) { contenu().querySelector(".etat-chargement").outerHTML = etatErreur(e.message); return; }

    contenu().querySelector(".etat-chargement").outerHTML =
      '<div class="carte">' + eleves.map((e) => ligneEleveStatut(e)).join("") + "</div>" +
      '<div class="barre-enregistrer"><button class="bouton-principal" id="bouton-enregistrer-pointage">Enregistrer le pointage</button></div>';

    contenu().querySelectorAll(".trois-etats").forEach((groupe) => {
      groupe.querySelectorAll(".etat-bouton").forEach((bouton) => {
        bouton.addEventListener("click", () => {
          groupe.dataset.statut = bouton.dataset.statut;
          groupe.querySelectorAll(".etat-bouton").forEach((b) => b.removeAttribute("data-actif"));
          bouton.setAttribute("data-actif", bouton.dataset.statut);
        });
      });
    });

    document.getElementById("bouton-enregistrer-pointage").addEventListener("click", async () => {
      const bouton = document.getElementById("bouton-enregistrer-pointage");
      bouton.disabled = true;
      bouton.textContent = "Enregistrement…";

      const lignes = [];
      contenu().querySelectorAll(".trois-etats").forEach((groupe) => {
        lignes.push({ eleve_id: parseInt(groupe.dataset.eleve, 10), statut: groupe.dataset.statut || "present" });
      });
      const corps = { emploi_du_temps_id: parseInt(ctx.emploiDuTempsId, 10), date: ctx.date, pointages: lignes };

      try {
        await requeteApi("/pointages", { method: "POST", corps }, true);
        toast("Pointage enregistré", "succes");
        aller("pointage");
      } catch (e) {
        if (e && e.horsLigne) {
          ajouterFileAttente({ chemin: "/pointages", methode: "POST", corps, libelle: "Pointage " + ctx.classeNom });
          toast("Pas de connexion : pointage conservé, envoi automatique dès le retour du réseau.", "attente");
          aller("pointage");
        } else {
          toast(e.message || "Échec de l'enregistrement.", "erreur");
        }
      } finally {
        bouton.disabled = false;
        bouton.textContent = "Enregistrer le pointage";
      }
    });
  }

  function ligneEleveStatut(e) {
    return '<div class="eleve-note">' +
      '<div class="eleve-nom">' + echapper(e.nom) + "<small>" + echapper(e.prenoms) + "</small></div>" +
      '<div class="trois-etats" data-eleve="' + e.eleve_id + '" data-statut="' + e.statut + '">' +
      etatBouton("present", "Présent", e.statut) + etatBouton("absent_justifie", "Justifié", e.statut) + etatBouton("absent_non_justifie", "Absent", e.statut) +
      "</div></div>";
  }
  function etatBouton(valeur, libelle, statutActuel) {
    return '<button type="button" class="etat-bouton" data-statut="' + valeur + '" ' +
      (statutActuel === valeur ? 'data-actif="' + valeur + '"' : "") + ">" + libelle + "</button>";
  }

  // -------------------------------------- Profil ----------------------------------------
  ecrans.profil = function () {
    const p = profil || {};
    const roleLisible = {
      admin: "Administrateur", professeur: "Professeur", directeur: "Directeur",
      censeur: "Censeur", chef_etablissement: "Chef d'établissement", secretaire: "Secrétaire",
    }[p.role] || p.role;

    const etatInstall = etatInstallationPWA();
    const carteInstallation =
      etatInstall === "installee"
        ? '<div class="carte"><div class="ligne-info"><span>Application</span><span>✓ Installée</span></div></div>'
        : '<div class="carte">' +
          '<button class="bouton-secondaire" id="bouton-installer-profil" style="width:100%;">Installer l\'application sur cet écran d\'accueil</button>' +
          (etatInstall === "ios" || etatInstall === "manuel"
            ? '<div id="instructions-installation-manuelle" style="margin-top:12px; font-size:13.5px; color:var(--texte-att);" hidden>' +
              texteInstructionsManuelles(etatInstall) +
              "</div>"
            : "") +
          "</div>";

    contenu().innerHTML =
      '<div class="carte" style="text-align:center;">' +
      '<div class="avatar-grand">' + echapper((p.nom || "?").slice(0, 1).toUpperCase()) + "</div>" +
      "<h2 style=\"margin:0 0 2px;\">" + echapper(p.nom || "") + "</h2>" +
      '<p style="color:var(--texte-att); margin:0;">' + echapper(roleLisible || "") + "</p></div>" +
      '<div class="carte">' +
      '<div class="ligne-info"><span>Identifiant</span><span>' + echapper(p.identifiant || "") + "</span></div>" +
      '<div class="ligne-info"><span>Établissement</span><span>' + echapper(document.getElementById("entete-nom-etab").textContent) + "</span></div>" +
      "</div>" +
      carteInstallation +
      '<button class="bouton-danger" id="bouton-deconnexion">Se déconnecter</button>';

    const boutonInstallerProfil = document.getElementById("bouton-installer-profil");
    if (boutonInstallerProfil) boutonInstallerProfil.addEventListener("click", gererClicInstallationProfil);

    document.getElementById("bouton-deconnexion").addEventListener("click", async () => {
      try { await requeteApi("/auth/logout", { method: "POST" }); } catch (e) { /* déconnexion locale malgré tout */ }
      viderSession();
      window.location.reload();
    });
  };

  // ------------------------------------- Démarrage ----------------------------------------
  function initialiser() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/view/service-worker.js", { scope: "/view/" }).catch(() => {});
    }
    setInterval(traiterFileAttente, 20000);
    if (connecte()) demarrerApp();
    else afficherEcranConnexion();
  }

  initialiser();
})();
