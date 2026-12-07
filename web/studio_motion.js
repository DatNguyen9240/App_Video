/**
 * Studio Motion Controller — GSAP 3 + ScrollTrigger (60fps Compositor-Only)
 *
 * Follows GSAP best practices:
 * - Single ScrollTrigger registration
 * - Scoped gsap.context() with full ctx.revert() cleanup on tab switch / unmount
 * - Only GPU-composited transforms (x, y, scale) and opacity/autoAlpha
 * - ScrollTrigger.batch() for card grids + debounced ScrollTrigger.refresh()
 * - gsap.matchMedia() reduced-motion gate (WCAG 2.3.3)
 */
(function () {
  let registered = false;
  let activeContext = null;
  let refreshTimer = null;

  function hasGsap() {
    return typeof window !== 'undefined' && typeof window.gsap !== 'undefined';
  }

  function ensureRegistered() {
    if (!hasGsap()) return false;
    if (!registered) {
      if (typeof window.ScrollTrigger !== 'undefined') {
        window.gsap.registerPlugin(window.ScrollTrigger);
      }
      registered = true;
    }
    return true;
  }

  function isReducedMotion() {
    return (
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    );
  }

  function findActiveTabRoot() {
    const mains = document.querySelectorAll('.datta-content > main');
    for (let i = 0; i < mains.length; i++) {
      if (mains[i].style.display !== 'none') return mains[i];
    }
    return document.querySelector('.datta-content') || document.body;
  }

  function cleanup() {
    if (refreshTimer) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
    if (activeContext && typeof activeContext.revert === 'function') {
      activeContext.revert();
      activeContext = null;
    }
  }

  function animateTabEnter(containerEl) {
    if (!ensureRegistered() || isReducedMotion()) return;
    const scopeEl = containerEl || findActiveTabRoot();
    if (!scopeEl) return;

    cleanup();

    const gsap = window.gsap;
    const ScrollTrigger = window.ScrollTrigger;

    activeContext = gsap.context(() => {
      const mm = gsap.matchMedia();
      mm.add('(prefers-reduced-motion: no-preference)', () => {
        // Primary sections & cards entrance using compositor-only transform + opacity
        const panels = scopeEl.querySelectorAll('.datta-card, .glass-panel');
        const visiblePanels = Array.from(panels).filter(
          el => el.offsetParent !== null && !el.closest('[style*="display: none"]')
        );
        if (visiblePanels.length > 0 && visiblePanels.length <= 24) {
          gsap.fromTo(
            visiblePanels,
            { y: 12, autoAlpha: 0 },
            {
              y: 0,
              autoAlpha: 1,
              duration: 0.28,
              ease: 'power3.out',
              stagger: 0.035,
              overwrite: 'auto',
              clearProps: 'transform,opacity,visibility'
            }
          );
        }

        // Scroll-triggered batch reveal for dense media/creator card grids
        if (typeof ScrollTrigger !== 'undefined') {
          const cards = scopeEl.querySelectorAll('.sage-reveal-card');
          if (cards.length > 0) {
            gsap.set(cards, { y: 14, opacity: 0 });
            ScrollTrigger.batch(cards, {
              interval: 0.08,
              batchMax: 6,
              once: true,
              start: 'top 92%',
              onEnter: (batch) => {
                gsap.to(batch, {
                  y: 0,
                  opacity: 1,
                  duration: 0.3,
                  ease: 'power2.out',
                  stagger: 0.04,
                  overwrite: 'auto',
                  clearProps: 'transform,opacity'
                });
              }
            });
          }
        }
      });
    }, scopeEl);
  }

  function refreshBatch(containerEl) {
    if (!ensureRegistered()) return;
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      if (typeof window.ScrollTrigger !== 'undefined') {
        window.ScrollTrigger.refresh();
      }
      if (!isReducedMotion() && containerEl) {
        const cards = containerEl.querySelectorAll('.sage-reveal-card');
        if (cards.length > 0 && cards.length <= 18) {
          window.gsap.fromTo(
            cards,
            { y: 10, opacity: 0 },
            {
              y: 0,
              opacity: 1,
              duration: 0.24,
              ease: 'power2.out',
              stagger: 0.025,
              overwrite: 'auto',
              clearProps: 'transform,opacity'
            }
          );
        }
      }
    }, 80);
  }

  function init() {
    ensureRegistered();
    animateTabEnter();
  }

  window.StudioMotion = {
    init,
    animateTabEnter,
    refreshBatch,
    cleanup
  };
})();

