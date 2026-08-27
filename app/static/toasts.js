// Notifications "toast" flottantes : chaque message flash disparaît
// automatiquement après quelques secondes, avec une transition de sortie
// fluide. Un clic sur le × ferme immédiatement.
document.addEventListener("DOMContentLoaded", function () {
  var conteneur = document.getElementById("toast-conteneur");
  if (!conteneur) return;

  var toasts = conteneur.querySelectorAll(".toast");
  toasts.forEach(function (toast, index) {
    // Décalage pour un effet d'apparition en cascade si plusieurs messages
    setTimeout(function () {
      toast.classList.add("toast-visible");
    }, 30 + index * 80);

    // Les erreurs restent affichées plus longtemps (le temps de les lire)
    var duree = toast.classList.contains("toast-danger") ? 8000 : 4500;
    setTimeout(function () {
      fermerToast(toast);
    }, duree);
  });

  function fermerToast(toast) {
    if (!toast || !toast.parentElement) return;
    toast.classList.remove("toast-visible");
    toast.classList.add("toast-sortie");
    setTimeout(function () {
      if (toast.parentElement) toast.remove();
    }, 300);
  }
});
