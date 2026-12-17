const reducedMotion =
  typeof window !== 'undefined' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const revealSelector = [
  '.hero-copy',
  '.plan-card',
  '.trip-banner',
  '.section-head',
  '.page-head',
  '.trip-card',
  '.panel-card',
  '.agent-card',
  '.check-card',
  '.metric-card',
  '.pass-banner',
  '.approval-card',
  '.preview-frame',
  '.cta-panel',
  '.subnav',
  '.filter-bar',
].join(', ');

const spotlightSelector = [
  '.trip-card',
  '.panel-card',
  '.agent-card',
  '.check-card',
  '.plan-card',
  '.metric-card',
].join(', ');

let observer: IntersectionObserver | null = null;

function getObserver(): IntersectionObserver {
  if (!observer) {
    observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          observer?.unobserve(entry.target);
        });
      },
      { threshold: 0.06, rootMargin: '0px 0px -24px 0px' },
    );
  }
  return observer;
}

function setupSpotlight(el: Element): void {
  if (el.getAttribute('data-spotlight-ready') === 'true') return;
  el.setAttribute('data-spotlight-ready', 'true');
  el.classList.add('spotlight');
  el.addEventListener('pointermove', (event) => {
    const pointerEvent = event as PointerEvent;
    const rect = el.getBoundingClientRect();
    const target = el as HTMLElement;
    target.style.setProperty('--mx', `${pointerEvent.clientX - rect.left}px`);
    target.style.setProperty('--my', `${pointerEvent.clientY - rect.top}px`);
  });
}

export function enhanceMotion(root: ParentNode = document): void {
  if (reducedMotion) return;

  const groups = new Map<Node, number>();
  root.querySelectorAll(revealSelector).forEach((el) => {
    if (el.getAttribute('data-reveal-ready') === 'true') return;
    if (el.classList.contains('reveal')) return;
    el.setAttribute('data-reveal-ready', 'true');
    el.classList.add('reveal');
    const parent = el.parentElement ?? document.body;
    const index = groups.get(parent) ?? 0;
    groups.set(parent, index + 1);
    (el as HTMLElement).style.setProperty('--reveal-delay', `${Math.min(index * 65, 260)}ms`);
    getObserver().observe(el);
  });

  root.querySelectorAll(spotlightSelector).forEach(setupSpotlight);
}

export function installRipple(): void {
  if (reducedMotion) return;
  document.addEventListener('pointerdown', (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const button = target.closest('.btn, .n-button');
    if (!(button instanceof HTMLElement)) return;
    if (button.getAttribute('data-no-ripple') === 'true') return;
    const rect = button.getBoundingClientRect();
    const size = Math.max(rect.width, rect.height) * 0.65;
    const ripple = document.createElement('span');
    ripple.className = 'ripple';
    ripple.style.width = `${size}px`;
    ripple.style.height = `${size}px`;
    ripple.style.left = `${event.clientX - rect.left - size / 2}px`;
    ripple.style.top = `${event.clientY - rect.top - size / 2}px`;
    button.appendChild(ripple);
    ripple.addEventListener('animationend', () => ripple.remove(), { once: true });
  });
}
