// <machine-picker>: a "Machine" field row in the style of the Notes app's
// destination fields, which opens a list of machines with each one's status.
// Self-contained (no imports, styles injected once), so any Studio app can
// serve this one file and drop the element in.
//
//   <script src="/assets/machine-picker.js"></script>
//   <machine-picker label="Machine" steppers></machine-picker>
//
//   picker.items = [{ value, label, note, status, detail }, ...];
//     status: ready | connecting | no_access | offline | error (drives the dot)
//     note:   short text after the name ("this machine")
//     detail: right-hand text in the list ("9 apps", "No access yet")
//   picker.value = 'work-box';
//   picker.addEventListener('change', (event) => event.detail.value);
//   picker.isOpen  // true while the list is showing (let the page ignore its own keys)
//   picker.step(1) // next machine (-1 previous); fires 'change'
//
// Colours come from CSS variables with fallbacks: --mp-ink, --mp-muted,
// --mp-line, --mp-surface, --mp-bg, --mp-hover, --mp-accent, --mp-ok,
// --mp-wait, --mp-problem.
(() => {
  if (customElements.get('machine-picker')) return;

  const STYLE = `
machine-picker { display: block; position: relative; --mp-row: 48px; }
machine-picker .mp-field { display: flex; align-items: center; gap: 12px; min-height: var(--mp-row); border-bottom: 1px solid var(--mp-line, #e5e8e0); }
machine-picker .mp-label { width: 64px; flex: none; color: var(--mp-muted, #8b9989); font-size: 11px; }
machine-picker .mp-trigger { flex: 1; min-width: 0; min-height: var(--mp-row); display: flex; align-items: center; gap: 9px; padding: 0; border: 0; background: transparent; color: var(--mp-ink, #435144); font: inherit; font-size: 16px; text-align: left; cursor: pointer; }
machine-picker .mp-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
machine-picker .mp-note { flex: none; color: var(--mp-muted, #8b9989); font-size: 12px; }
machine-picker .mp-chevron { flex: none; width: 16px; height: 16px; margin-left: auto; fill: none; stroke: currentColor; stroke-width: 2.2; stroke-linecap: round; stroke-linejoin: round; }
machine-picker .mp-step { flex: none; width: 44px; height: var(--mp-row); display: inline-grid; place-items: center; padding: 0; border: 0; background: transparent; color: var(--mp-muted, #7e907e); cursor: pointer; }
machine-picker .mp-step:hover, machine-picker .mp-trigger:hover .mp-chevron { color: var(--mp-ink, #344b37); }
machine-picker .mp-step svg { width: 20px; height: 20px; fill: none; stroke: currentColor; stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
machine-picker .mp-dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: #989087; }
machine-picker .mp-dot.ready { background: var(--mp-ok, #54805b); }
machine-picker .mp-dot.connecting { background: var(--mp-wait, #c7a24a); animation: mp-pulse 1.1s ease-in-out infinite; }
machine-picker .mp-dot.no_access, machine-picker .mp-dot.offline, machine-picker .mp-dot.error { background: var(--mp-problem, #b5651d); }
@keyframes mp-pulse { 50% { opacity: .35; } }
machine-picker .mp-backdrop { position: fixed; inset: 0; z-index: 40; background: transparent; }
machine-picker .mp-list { position: absolute; z-index: 41; left: 0; right: 0; top: calc(100% + 4px); max-height: min(60vh, 460px); overflow-y: auto; padding: 6px 0; border: 1px solid var(--mp-line, #e5e8e0); border-radius: 12px; background: var(--mp-surface, #fff); box-shadow: 0 10px 30px #2a231c24; }
machine-picker .mp-option { width: 100%; min-height: 52px; display: flex; align-items: center; gap: 11px; padding: 6px 16px; border: 0; background: transparent; color: var(--mp-ink, #435144); font: inherit; font-size: 15px; text-align: left; cursor: pointer; }
machine-picker .mp-option:hover, machine-picker .mp-option.active { background: var(--mp-hover, #f1ece4); }
machine-picker .mp-option[aria-selected="true"] { font-weight: 620; }
machine-picker .mp-option[aria-selected="true"]::after { content: ''; width: 9px; height: 5px; margin-left: 2px; border-left: 2px solid currentColor; border-bottom: 2px solid currentColor; transform: rotate(-45deg) translateY(-2px); }
machine-picker .mp-option .mp-detail { margin-left: auto; color: var(--mp-muted, #8b9989); font-size: 12px; font-weight: 400; white-space: nowrap; }
machine-picker .mp-sheet-title { display: none; }
@media (max-width: 560px) {
  machine-picker .mp-backdrop { background: #1d1b1940; }
  machine-picker .mp-list { position: fixed; left: 0; right: 0; top: auto; bottom: 0; max-height: 72vh; padding: 4px 0 max(10px, env(safe-area-inset-bottom)); border-radius: 18px 18px 0 0; border-width: 1px 0 0; }
  machine-picker .mp-sheet-title { display: block; padding: 14px 18px 8px; color: var(--mp-muted, #8b9989); font-size: 12px; }
  /* Narrow: the machine's name wins the row; its note still shows in the list. */
  machine-picker .mp-label { width: auto; }
  machine-picker .mp-field { gap: 10px; }
  machine-picker .mp-trigger .mp-note { display: none; }
  machine-picker .mp-step { width: 44px; }
  machine-picker .mp-option { min-height: 58px; padding: 6px 18px; font-size: 16px; }
}
@media (prefers-color-scheme: dark) {
  machine-picker .mp-list { box-shadow: 0 10px 30px #00000066; }
}`;

  const chevron = '<svg class="mp-chevron" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9.5 12 15l6-5.5"/></svg>';
  const arrow = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));

  class MachinePicker extends HTMLElement {
    constructor() {
      super();
      this._items = [];
      this._value = '';
      this._open = false;
      this._active = -1;
      this._onKey = this._onKey.bind(this);
    }

    connectedCallback() {
      if (!document.getElementById('machine-picker-style')) {
        const style = document.createElement('style');
        style.id = 'machine-picker-style';
        style.textContent = STYLE;
        document.head.append(style);
      }
      if (!this._built) this._build();
    }

    get items() { return this._items; }
    set items(rows) {
      this._items = Array.isArray(rows) ? rows : [];
      this._renderField();
      if (this._open) this._renderList();
    }

    get value() { return this._value; }
    set value(next) {
      this._value = String(next ?? '');
      this._renderField();
      if (this._open) this._renderList();
    }

    get isOpen() { return this._open; }

    step(delta) {
      if (!this._items.length) return;
      const index = this._items.findIndex((item) => item.value === this._value);
      const next = this._items[(index + delta + this._items.length) % this._items.length];
      this._choose(next.value);
    }

    _build() {
      this._built = true;
      const label = this.getAttribute('label') || 'Machine';
      const steppers = this.hasAttribute('steppers') ? `
        <button class="mp-step" type="button" data-step="-1" aria-label="Previous ${escapeHtml(label.toLowerCase())}" title="Previous">${arrow('M14.5 6 8.5 12l6 6')}</button>
        <button class="mp-step" type="button" data-step="1" aria-label="Next ${escapeHtml(label.toLowerCase())}" title="Next">${arrow('M9.5 6l6 6-6 6')}</button>` : '';
      this.innerHTML = `
        <div class="mp-field">
          <span class="mp-label" id="mp-label-${this._uid()}">${escapeHtml(label)}</span>
          <button class="mp-trigger" type="button" aria-haspopup="listbox" aria-expanded="false" aria-labelledby="mp-label-${this._uid()} mp-current-${this._uid()}">
            <span class="mp-dot"></span><span class="mp-name" id="mp-current-${this._uid()}"></span><span class="mp-note"></span>${chevron}
          </button>${steppers}
        </div>`;
      this._trigger = this.querySelector('.mp-trigger');
      this._trigger.addEventListener('click', () => (this._open ? this.close() : this.openList()));
      this.querySelectorAll('[data-step]').forEach((button) => {
        button.addEventListener('click', () => this.step(Number(button.dataset.step)));
      });
      this._renderField();
    }

    _uid() {
      if (!this._id) this._id = Math.random().toString(36).slice(2, 8);
      return this._id;
    }

    _current() {
      return this._items.find((item) => item.value === this._value);
    }

    _renderField() {
      if (!this._trigger) return;
      const item = this._current();
      this._trigger.querySelector('.mp-dot').className = `mp-dot ${item?.status || ''}`;
      this._trigger.querySelector('.mp-name').textContent = item ? item.label : (this._items.length ? 'Choose a machine' : 'Loading machines...');
      this._trigger.querySelector('.mp-note').textContent = item?.note || '';
      this._trigger.title = item?.statusText || '';
    }

    openList() {
      if (this._open || !this._items.length) return;
      this._open = true;
      this._active = Math.max(0, this._items.findIndex((item) => item.value === this._value));
      this._backdrop = document.createElement('div');
      this._backdrop.className = 'mp-backdrop';
      this._backdrop.addEventListener('click', () => this.close());
      this._list = document.createElement('div');
      this._list.className = 'mp-list';
      this._list.setAttribute('role', 'listbox');
      this._list.addEventListener('click', (event) => {
        const option = event.target.closest('[data-value]');
        if (option) this._choose(option.dataset.value);
      });
      this.append(this._backdrop, this._list);
      this._renderList();
      this._trigger.setAttribute('aria-expanded', 'true');
      document.addEventListener('keydown', this._onKey, true);
    }

    close() {
      if (!this._open) return;
      this._open = false;
      this._backdrop?.remove();
      this._list?.remove();
      this._trigger.setAttribute('aria-expanded', 'false');
      document.removeEventListener('keydown', this._onKey, true);
    }

    _renderList() {
      const title = escapeHtml(this.getAttribute('label') || 'Machine');
      this._list.innerHTML = `<div class="mp-sheet-title">${title}</div>` + this._items.map((item, index) => `
        <button class="mp-option${index === this._active ? ' active' : ''}" type="button" role="option"
          aria-selected="${item.value === this._value}" data-value="${escapeHtml(item.value)}">
          <span class="mp-dot ${escapeHtml(item.status || '')}"></span>
          <span class="mp-name">${escapeHtml(item.label)}</span>
          ${item.note ? `<span class="mp-note">${escapeHtml(item.note)}</span>` : ''}
          <span class="mp-detail">${escapeHtml(item.detail || '')}</span>
        </button>`).join('');
      this._list.querySelector('.mp-option.active')?.scrollIntoView({ block: 'nearest' });
    }

    _choose(value) {
      this.close();
      if (value === this._value) return;
      this.value = value;
      this.dispatchEvent(new CustomEvent('change', { detail: { value }, bubbles: true }));
    }

    _onKey(event) {
      // While open, the list owns the keyboard; the page sees none of it.
      event.stopPropagation();
      const count = this._items.length;
      if (event.key === 'Escape' || event.key === 'Tab') {
        event.preventDefault();
        this.close();
        this._trigger.focus();
      } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        this._active = (this._active + (event.key === 'ArrowDown' ? 1 : -1) + count) % count;
        this._renderList();
      } else if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        if (this._items[this._active]) this._choose(this._items[this._active].value);
        this._trigger.focus();
      } else if (event.key.length === 1 && /\S/.test(event.key)) {
        // Type-ahead: jump to the next machine starting with that letter.
        const letter = event.key.toLowerCase();
        for (let offset = 1; offset <= count; offset += 1) {
          const index = (this._active + offset) % count;
          if (this._items[index].label.toLowerCase().startsWith(letter)) {
            this._active = index;
            this._renderList();
            break;
          }
        }
      }
    }
  }

  customElements.define('machine-picker', MachinePicker);
})();
