const toast = document.getElementById('toast');
let toastTimer;

function showToast(message) {
  if (!toast) return;
  toast.textContent = message;
  toast.classList.add('is-show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('is-show'), 2400);
}

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/* ---------- 滚动入场 ---------- */
const revealTargets = document.querySelectorAll(
  '.hero-copy, .plan-card, .trip-banner, .section-head, .page-head, .trip-card, .panel-card, .agent-card, .check-card, .metric-card, .pass-banner, .approval-card, .preview-frame, .cta-panel, .subnav'
);

if ('IntersectionObserver' in window && !reducedMotion) {
  const groupCounts = new Map();
  revealTargets.forEach((el) => {
    el.classList.add('reveal');
    const parent = el.parentElement || document.body;
    const index = groupCounts.get(parent) || 0;
    groupCounts.set(parent, index + 1);
    el.style.setProperty('--reveal-delay', `${Math.min(index * 65, 260)}ms`);
  });

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('is-visible');
        observer.unobserve(entry.target);
      });
    },
    { threshold: 0.08, rootMargin: '0px 0px -36px 0px' }
  );
  revealTargets.forEach((el) => observer.observe(el));
}

/* ---------- 鼠标跟随高光 ---------- */
if (!reducedMotion) {
  document
    .querySelectorAll('.trip-card, .panel-card, .agent-card, .check-card, .plan-card, .metric-card')
    .forEach((card) => {
      card.classList.add('spotlight');
      card.addEventListener('pointermove', (event) => {
        const rect = card.getBoundingClientRect();
        card.style.setProperty('--mx', `${event.clientX - rect.left}px`);
        card.style.setProperty('--my', `${event.clientY - rect.top}px`);
      });
    });
}

/* ---------- 按钮涟漪 ---------- */
if (!reducedMotion) {
  document.querySelectorAll('.btn').forEach((btn) => {
    btn.addEventListener('pointerdown', (event) => {
      const rect = btn.getBoundingClientRect();
      const size = Math.max(rect.width, rect.height) * 0.65;
      const ripple = document.createElement('span');
      ripple.className = 'ripple';
      ripple.style.width = `${size}px`;
      ripple.style.height = `${size}px`;
      ripple.style.left = `${event.clientX - rect.left - size / 2}px`;
      ripple.style.top = `${event.clientY - rect.top - size / 2}px`;
      btn.appendChild(ripple);
      ripple.addEventListener('animationend', () => ripple.remove());
    });
  });
}

/* ---------- 日期选择 ---------- */
document.querySelectorAll('.day-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    if (btn.getAttribute('aria-selected') === 'true') return;
    document.querySelectorAll('.day-btn').forEach((other) => {
      other.setAttribute('aria-selected', String(other === btn));
    });
    document.querySelectorAll('.day-panel').forEach((panel) => {
      panel.hidden = panel.id !== `day-${btn.dataset.day}`;
    });
  });
});

/* ---------- 灵感标签填充 ---------- */
document.querySelectorAll('.idea-chip').forEach((chip) => {
  chip.addEventListener('click', () => {
    const input = document.getElementById('trip-input');
    if (!input) return;
    input.value = chip.dataset.prompt || chip.textContent.trim();
    input.focus();
    input.classList.remove('is-pulse');
    void input.offsetWidth;
    input.classList.add('is-pulse');
    input.addEventListener('animationend', () => input.classList.remove('is-pulse'), { once: true });
  });
});

/* ---------- 行程筛选与搜索 ---------- */
const filterButtons = Array.from(document.querySelectorAll('.filter-tabs button'));
const searchInput = document.querySelector('.search-box input');
const tripCards = Array.from(document.querySelectorAll('[data-trip-status]'));
let activeFilter = 'all';

function applyTripFilter() {
  if (!tripCards.length) return;
  const keyword = (searchInput?.value || '').trim().toLowerCase();
  tripCards.forEach((card) => {
    const matchStatus = activeFilter === 'all' || card.dataset.tripStatus === activeFilter;
    const matchKeyword = !keyword || card.textContent.toLowerCase().includes(keyword);
    const visible = matchStatus && matchKeyword;
    if (visible) {
      const wasHidden = card.style.display === 'none';
      card.style.display = '';
      if (wasHidden && !reducedMotion) {
        card.classList.remove('pop-in');
        void card.offsetWidth;
        card.classList.add('pop-in');
        card.addEventListener('animationend', () => card.classList.remove('pop-in'), { once: true });
      }
    } else {
      card.style.display = 'none';
    }
  });
}

filterButtons.forEach((btn) => {
  btn.addEventListener('click', () => {
    activeFilter = btn.dataset.filter || 'all';
    filterButtons.forEach((other) => {
      other.classList.toggle('is-active', other === btn);
    });
    applyTripFilter();
  });
});

if (searchInput) {
  searchInput.addEventListener('input', applyTripFilter);
}

/* ---------- 审批交互 ---------- */
const rejectToggle = document.getElementById('reject-toggle');
const rejectBox = document.getElementById('reject-box');
if (rejectToggle && rejectBox) {
  rejectToggle.addEventListener('click', () => {
    const open = rejectBox.classList.toggle('is-open');
    rejectToggle.setAttribute('aria-expanded', String(open));
    if (open) rejectBox.querySelector('textarea')?.focus();
  });
}

const rejectSubmit = document.getElementById('reject-submit');
if (rejectSubmit) {
  rejectSubmit.addEventListener('click', () => {
    const textarea = rejectBox?.querySelector('textarea');
    if (!textarea || !textarea.value.trim()) {
      showToast('驳回需要填写修改意见');
      return;
    }
    showToast('已提交驳回意见，将重新规划行程（预览示意）');
  });
}

const approveBtn = document.getElementById('approve-btn');
if (approveBtn) {
  approveBtn.addEventListener('click', (event) => {
    event.preventDefault();
    if (approveBtn.classList.contains('is-loading')) return;
    approveBtn.classList.add('is-loading');
    approveBtn.innerHTML = '<i data-icon="loader"></i>正在生成行程交付包…';
    if (typeof renderIcons === 'function') renderIcons();
    showToast('审批已记录，正在写入交付包…');
    setTimeout(() => {
      window.location.href = approveBtn.getAttribute('href');
    }, 900);
  });
}

document.querySelectorAll('[data-toast]').forEach((el) => {
  el.addEventListener('click', (event) => {
    if (el.tagName === 'A' && el.getAttribute('href')?.startsWith('#')) {
      event.preventDefault();
    }
    showToast(el.dataset.toast);
  });
});
