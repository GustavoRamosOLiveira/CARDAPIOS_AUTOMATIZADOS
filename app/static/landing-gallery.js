
(() => {
  "use strict";

  function initializeLandingGalleries() {
    const galleries = document.querySelectorAll("[data-landing-gallery]");

    galleries.forEach((gallery) => {
      if (gallery.dataset.initialized === "true") return;

      gallery.dataset.initialized = "true";

      const images = Array.from(
        gallery.querySelectorAll(".landing-gallery-image")
      );

      if (images.length === 0) return;

      if (images.length === 1) {
    images[0].hidden = false;

  const counter = gallery.querySelector("[data-gallery-counter]");
  if (counter) counter.textContent = "1 / 1";

  return;
}

      const previous = gallery.querySelector("[data-gallery-prev]");
      const next = gallery.querySelector("[data-gallery-next]");
      const counter = gallery.querySelector("[data-gallery-counter]");

      let current = 0;

      const configuredInterval = Number(gallery.dataset.interval);

      const interval = Number.isFinite(configuredInterval)
        ? Math.min(15000, Math.max(2000, configuredInterval))
        : 5000;

      function show(index) {
        current = (index + images.length) % images.length;

        images.forEach((image, imageIndex) => {
          image.hidden = imageIndex !== current;
        });

        if (counter) {
          counter.textContent = `${current + 1} / ${images.length}`;
        }
      }

      previous?.addEventListener("click", () => {
        show(current - 1);
      });

      next?.addEventListener("click", () => {
        show(current + 1);
      });

      show(0);

      if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        window.setInterval(() => {
          if (!document.hidden) {
            show(current + 1);
          }
        }, interval);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializeLandingGalleries);
  } else {
    initializeLandingGalleries();
  }
})();
