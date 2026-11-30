// Alarm Bypass Card — tick zones, press Apply, enter PIN. PIN goes straight to the panel (via neoconnect.bypass_zone, or neohub_tools.bypass_zone on older installs) and is never stored.
class AlarmBypassCard extends HTMLElement {
  setConfig(config) {
    this.config = config || {};
    this._desired = {};      // switch entity_id -> desired bypass bool (only for touched rows)
    this._pin = '';
    this._busy = false;
    this._msg = '';
    if (!this.shadowRoot) this.attachShadow({ mode: 'open' });
  }
  set hass(hass) {
    this._hass = hass;
    if (!this._pinOpen) this._render();
  }
  getCardSize() { return 8; }

  _zones() {
    const h = this._hass;
    // Bypass switches: NeoConnect / NeoHub Tools switches carry zone_number + zone_open attributes.
    const sensorFor = (zone, sw) => {
      const legacy = sw.replace('switch.neohub_tools_bypass_', 'binary_sensor.alarm_');
      if (h.states[legacy]) return legacy;
      return Object.keys(h.states).find(e => e.startsWith('binary_sensor.') && !e.endsWith('_trouble')
        && h.states[e].attributes.zone_number === zone && 'bypassed' in h.states[e].attributes);
    };
    return Object.keys(h.states)
      .filter(e => e.startsWith('switch.') && h.states[e].attributes.zone_number !== undefined
        && 'zone_open' in h.states[e].attributes)
      .map(sw => {
        const s = h.states[sw];
        const sensor = sensorFor(s.attributes.zone_number, sw);
        const ss = sensor ? h.states[sensor] : undefined;
        const name = (ss && ss.attributes.friendly_name ? ss.attributes.friendly_name : s.attributes.friendly_name || sw)
          .replace('DSC Neo Alarm ', '').replace('NeoHub Tools Bypass ', '').replace(/^Bypass /, '').replace(/ Sensor$/, ' PIR');
        const types = this.config.zone_types || {};
        const ztype = types[s.attributes.zone_number];
        const notArmed = ztype === 'Not armed';
        // Panel programming flags from the plugin ([002] zone attributes); undefined until read.
        const noBypass = s.attributes.bypassable === false && !notArmed;
        const forceArm = s.attributes.force_armable === true && !notArmed;
        return { sw, zone: s.attributes.zone_number, name, ztype, notArmed, noBypass, forceArm, bypassed: s.state === 'on', open: ss ? ss.state === 'on' : false, avail: s.state !== 'unavailable' && !notArmed && !noBypass };
      })
      .filter(z => !(this.config.exclude || ['key_switch', 'system_tamper', 'fake_dly', 'delay_zone'])
        .some(x => z.sw.includes(x)))
      .sort((a, b) => (a.zone || 0) - (b.zone || 0));
  }
  // Service domain: card option service_domain, else NeoConnect if installed, else legacy NeoHub Tools.
  _domain() {
    const svc = (this._hass && this._hass.services) || {};
    return this.config.service_domain || (svc.neoconnect ? 'neoconnect' : 'neohub_tools');
  }
  _checked(z) { return z.sw in this._desired ? this._desired[z.sw] : z.bypassed; }
  _changes() {
    return this._zones().filter(z => z.sw in this._desired && this._desired[z.sw] !== z.bypassed);
  }

  _render() {
    if (!this._hass) return;
    const zones = this._zones();
    const changes = this._changes();
    const rows = zones.map(z => `
      <label class="row ${this._checked(z) ? 'on' : ''}">
        <input type="checkbox" data-sw="${z.sw}" ${this._checked(z) ? 'checked' : ''} ${z.avail && !this._sending ? '' : 'disabled'}>
        <span class="name">${z.name}${z.ztype ? `<span class="type ${z.notArmed ? 'na' : ''}">${z.ztype}${z.noBypass ? ' · <b class="nb">Can\'t be bypassed</b>' : ''}</span>` : ''}</span>
        ${z.forceArm ? '<span class="chip fa" title="Panel arms even if this is open; it is ignored until it closes">Force arm</span>' : ''}
        ${z.open ? '<span class="chip open">Open</span>' : ''}
        ${z.bypassed ? '<span class="chip byp">Bypassed</span>' : ''}
      </label>`).join('');
    const nb = changes.filter(c => this._desired[c.sw]).length;
    const nu = changes.length - nb;
    const label = changes.length ? `Apply: ${[nb ? nb + ' bypass' : '', nu ? nu + ' un-bypass' : ''].filter(x => x).join(', ')}` : 'Tick zones to bypass';
    this.shadowRoot.innerHTML = `
      <style>${AlarmBypassCard.css}</style>
      <ha-card>
        <div class="head"><span>${this.config.title || 'Bypass zones'}</span>
          <span class="tools"><button class="link" id="open">Tick open</button><button class="link" id="clear">Clear all</button></span></div>
        <div class="list">${rows}</div>
        ${this._sending ? '' : `<button class="apply" id="apply" ${changes.length ? '' : 'disabled'}>${label}</button>`}
      </ha-card>
      ${this._sending ? `<div class="toast"><span class="spin"></span>Sending to panel… ${this._sending.total > 1 ? `${this._sending.done + 1} of ${this._sending.total}` : ''}</div>` : ''}
      ${!this._sending && this._msg ? `<div class="toast ${this._msgErr ? 'err' : 'ok'}">${this._msg}</div>` : ''}
      ${this._pinOpen ? this._pinHtml() : ''}`;
    this.shadowRoot.querySelectorAll('input[type=checkbox]').forEach(cb =>
      cb.addEventListener('change', e => { this._desired[e.target.dataset.sw] = e.target.checked; this._msg = ''; this._render(); }));
    const q = id => this.shadowRoot.getElementById(id);
    q('open') && q('open').addEventListener('click', () => { zones.filter(z => z.open).forEach(z => this._desired[z.sw] = true); this._render(); });
    q('clear') && q('clear').addEventListener('click', () => { zones.forEach(z => this._desired[z.sw] = false); this._render(); });
    q('apply') && q('apply').addEventListener('click', () => { this._pin = ''; this._pinOpen = true; this._render(); });
    if (this._pinOpen) this._bindPin();
  }

  _pinHtml() {
    const dots = '●'.repeat(this._pin.length) || '<span class="hint">Enter PIN</span>';
    const keys = ['1','2','3','4','5','6','7','8','9','⌫','0','✓'];
    return `<div class="overlay"><div class="dlg">
      <div class="dtitle">Enter alarm PIN</div>
      <div class="dots">${dots}</div>
      <div class="pad">${keys.map(k => `<button class="key ${k === '✓' ? 'ok' : ''}" data-k="${k}">${k}</button>`).join('')}</div>
      <button class="link cancel" id="cancel">Cancel</button>
    </div></div>`;
  }
  _bindPin() {
    this.shadowRoot.querySelectorAll('.key').forEach(b => b.addEventListener('click', e => {
      const k = e.currentTarget.dataset.k;
      if (k === '⌫') this._pin = this._pin.slice(0, -1);
      else if (k === '✓') { if (this._pin.length) return this._apply(); }
      else if (this._pin.length < 8) this._pin += k;
      this._render();
    }));
    const c = this.shadowRoot.getElementById('cancel');
    c && c.addEventListener('click', () => { this._pin = ''; this._pinOpen = false; this._render(); });
  }

  _toast(message, duration) {
    // HA's own toast lives on the app root, so it survives leaving this page.
    const root = document.querySelector('home-assistant');
    (root || this).dispatchEvent(new CustomEvent('hass-notification', { detail: { message, duration }, bubbles: true, composed: true }));
  }
  _goBack() {
    const path = this.config.back_path || '/main-dash/security';
    window.history.pushState(null, '', path);
    window.dispatchEvent(new CustomEvent('location-changed', { detail: { replace: false } }));
  }

  async _apply() {
    const code = this._pin;
    const changes = this._changes();
    // Close the PIN pad and leave the bypass page straight away; progress + result show as HA toasts.
    this._pin = ''; this._pinOpen = false; this._msg = '';
    this._sending = { done: 0, total: changes.length };
    this._render();
    this._toast(`⏳ Sending ${changes.length} change${changes.length === 1 ? '' : 's'} to panel…`, 30000);
    this._goBack();
    const errs = [], ok = [];
    for (const z of changes) {
      try {
        // notifyOnError=false: errors are shown in this card's own toast instead of HA's generic one
        await this._hass.callService(this._domain(), 'bypass_zone', { zone: z.zone, bypass: this._desired[z.sw], code }, undefined, false);
        ok.push(`${this._desired[z.sw] ? 'Bypassed' : 'Un-bypassed'} ${z.name}`);
      } catch (e) { errs.push(`${z.name}: ${(e && e.message) || e}`); }
      this._sending.done++;
      this._render();
    }
    this._sending = null;
    this._desired = {};
    this._msgErr = errs.length > 0;
    this._msg = errs.length ? `⚠️ ${errs.join('<br>')}` : `✅ ${ok.length === 1 ? ok[0] : `Done: ${ok.length} zones`}`;
    this._toast(errs.length ? `⚠️ ${errs.join(' · ')}` : this._msg, errs.length ? 12000 : 5000);
    this._render();
    clearTimeout(this._msgT);
    this._msgT = setTimeout(() => { this._msg = ''; this._render(); }, errs.length ? 10000 : 4000);
  }
}
AlarmBypassCard.css = `
  ha-card { padding: 12px 12px 14px; }
  .head { display: flex; justify-content: space-between; align-items: center; font-size: 18px; font-weight: 600; padding: 4px 4px 10px; }
  .tools { display: flex; gap: 6px; }
  .link { background: none; border: none; color: var(--primary-color); font-size: 13px; font-weight: 600; cursor: pointer; padding: 4px 6px; }
  .list { display: flex; flex-direction: column; gap: 4px; }
  .row { display: flex; align-items: center; gap: 12px; padding: 10px 10px; border-radius: 12px; background: rgba(255,255,255,0.04); cursor: pointer; }
  .row.on { background: rgba(255,152,0,0.16); }
  .row input { width: 22px; height: 22px; accent-color: #FF9800; margin: 0; }
  .name { flex: 1; font-size: 15px; }
  .type { display: block; font-size: 11px; color: var(--secondary-text-color); margin-top: 1px; }
  .type.na { color: #ef9a9a; font-weight: 700; }
  .row:has(input:disabled) { opacity: 0.6; cursor: default; }
  .chip { font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px; }
  .chip.open { background: rgba(229,57,53,0.25); color: #ef9a9a; }
  .chip.byp { background: rgba(255,152,0,0.25); color: #ffcc80; }
  .chip.fa { background: rgba(66,165,245,0.22); color: #90caf9; }
  .nb { color: #ef9a9a; font-weight: 700; }
  .apply { margin-top: 12px; width: 100%; padding: 14px; border: none; border-radius: 14px; font-size: 15px; font-weight: 700; background: #FF9800; color: #000; cursor: pointer; }
  .apply:disabled { background: rgba(255,255,255,0.08); color: var(--secondary-text-color); cursor: default; }
  .toast { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); z-index: 9998; display: flex; align-items: center; gap: 10px; max-width: 90vw; padding: 10px 16px; border-radius: 999px; font-size: 14px; font-weight: 600; background: #323232; color: #fff; box-shadow: 0 4px 16px rgba(0,0,0,0.4); }
  .toast.ok { background: #2e7d32; }
  .toast.err { background: #b71c1c; border-radius: 14px; }
  .spin { width: 16px; height: 16px; border: 2px solid rgba(255,255,255,0.3); border-top-color: #fff; border-radius: 50%; animation: sp 0.8s linear infinite; }
  @keyframes sp { to { transform: rotate(360deg); } }
  .overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.6); display: flex; align-items: center; justify-content: center; z-index: 9999; }
  .dlg { background: var(--card-background-color, #1c1c1c); border-radius: 20px; padding: 20px; width: 280px; text-align: center; }
  .dtitle { font-size: 17px; font-weight: 700; margin-bottom: 10px; }
  .dots { font-size: 26px; letter-spacing: 6px; min-height: 36px; margin-bottom: 10px; }
  .hint { font-size: 14px; letter-spacing: 0; color: var(--secondary-text-color); }
  .pad { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
  .key { padding: 16px 0; font-size: 22px; font-weight: 600; border: none; border-radius: 14px; background: rgba(255,255,255,0.08); color: var(--primary-text-color); cursor: pointer; }
  .key.ok { background: #FF9800; color: #000; }
  .cancel { margin-top: 12px; }
`;
customElements.define('alarm-bypass-card', AlarmBypassCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: 'alarm-bypass-card', name: 'Alarm Bypass Card', description: 'Tick zones, Apply, enter PIN' });
