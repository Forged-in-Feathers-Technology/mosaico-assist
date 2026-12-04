import { createMemo, createSignal, For, onCleanup, onMount, Show, type Component } from 'solid-js';
import { createStore } from 'solid-js/store';
import {
  PRESENCE_CLEAR_DEFAULT_S,
  PRESENCE_CLEAR_S,
  PRESENCE_OCC_DEFAULT,
  SCREEN_DIM_DEFAULT_S,
  SCREEN_DIM_S,
  SCREEN_OFF_DEFAULT_S,
  SCREEN_OFF_S,
  fetchHa,
  fetchHaTest,
  saveHa,
  startHaTest,
  type HaAgent,
  type HaBrain,
  type HaPatch,
  type HaPipeline,
  type HaPresenceMode,
  type HaPresenceState,
  type HaSensitivity,
  type HaSlot,
  type HaSettings,
  type HaTestResult,
} from '../api/ha';
import { TabShell } from '../components/layout/TabShell';
import { PageHeader } from '../components/ui/PageHeader';
import { StaticConfigBlock } from '../components/ui/ConfigBlocks';
import { SelectInput, TextInput } from '../components/ui/FormField';
import { Button } from '../components/ui/Button';
import { SavePanel } from '../components/ui/SavePanel';
import { Banner } from '../components/ui/Banner';
import { Switch } from '../components/ui/Switch';
import { Modal } from '../components/ui/Modal';
import { t } from '../i18n';
import type { Dict } from '../i18n/en';
import { useDirtyTracker } from '../state/dirty';
import { pushToast } from '../state/toast';

type HaForm = {
  url_local: string;
  url_remote: string;
  active: HaSlot;
  token: string;
  pipeline: string;
  sensitivity: HaSensitivity;
  brain: HaBrain;
  brain_agent: string;
  allow_locks: boolean;
  allow_alarm: boolean;
  allow_covers: boolean;
  allow_scripts: boolean;
  presence_mode: HaPresenceMode;
  presence_clear_s: number;
  presence_occupied_entity: string;
  presence_control_entity: string;
  screen_dim_s: number;
  screen_off_s: number;
  satellite_entity: string;
};

const POLL_MS = 500;
const TEST_DEADLINE_MS = 12000;

/* Wire cause name (ma_ha_cause_name) to the copy key. Anything else uses haCauseUnknown. */
const CAUSE_KEYS: Record<string, string> = {
  url_invalid: 'haCauseUrlInvalid',
  no_token: 'haCauseNoToken',
  dns: 'haCauseDns',
  tcp: 'haCauseTcp',
  tls_untrusted: 'haCauseTlsUntrusted',
  tls_no_mem: 'haCauseTlsNoMem',
  tls_failed: 'haCauseTlsFailed',
  redirect: 'haCauseRedirect',
  not_ha: 'haCauseNotHa',
  auth_invalid: 'haCauseAuthInvalid',
  no_pipeline: 'haCauseNoPipeline',
  timeout: 'haCauseTimeout',
  busy: 'haCauseBusy',
};

/* The host shown in a failure comes from the URL field in this browser, never from the device. */
function hostOf(raw: string): string {
  const text = raw.trim();
  try {
    return new URL(text).host || text;
  } catch {
    return text;
  }
}

function fill(template: string, values: Record<string, string>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) => values[key] ?? match);
}

/* The same origin the device compares (ma_ha_url_same): scheme and host in any case, default port,
 * trailing slash. A URL the browser cannot parse falls back to the trimmed text. An empty address
 * is not an origin. */
function sameOrigin(a: string, b: string): boolean {
  const x = a.trim();
  const y = b.trim();
  if (x === '' || y === '') return false;
  if (x === y) return true;
  try {
    return new URL(x).origin === new URL(y).origin;
  } catch {
    return false;
  }
}

/* Presence status chip: the device-reported state to its copy key. */
const PRESENCE_STATUS_KEYS: Record<HaPresenceState, keyof Dict> = {
  off: 'haPresenceStOff',
  clear: 'haPresenceStClear',
  occupied: 'haPresenceStOcc',
  wait: 'haPresenceStWait',
  nocam: 'haPresenceStNoCam',
  error: 'haPresenceStErr',
  ask: 'haPresenceStAsk',
  denied: 'haPresenceStDenied',
};

const PRESENCE_CLEAR_KEYS: Record<number, keyof Dict> = {
  30: 'haPresenceClear30',
  60: 'haPresenceClear60',
  120: 'haPresenceClear120',
  300: 'haPresenceClear300',
  600: 'haPresenceClear600',
};

/* Screen times in seconds to their copy; 0 is never. */
const SCREEN_TIME_KEYS: Record<number, keyof Dict> = {
  0: 'haScreenNever',
  30: 'haScreenSec30',
  60: 'haScreenMin1',
  120: 'haScreenMin2',
  300: 'haScreenMin5',
  600: 'haScreenMin10',
  1800: 'haScreenMin30',
  3600: 'haScreenHour1',
};

/* The device's entity-id rule (ma_ha_entity_id_valid): lowercase domain, a dot, an object id,
 * under 128 characters. An empty field is allowed: it means "not set". */
const ENTITY_RE = /^[a-z_]+\.[a-z0-9_]+$/;
const OCC_DOMAINS = ['input_boolean'];
const CTL_DOMAINS = ['input_boolean', 'switch'];
const SAT_DOMAINS = ['assist_satellite'];

function entityBad(raw: string, domains: string[]): boolean {
  const id = raw.trim();
  if (id === '') return false;
  if (id.length >= 128 || !ENTITY_RE.test(id)) return true;
  return !domains.includes(id.slice(0, id.indexOf('.')));
}

/* Off must be later than Dim unless either is never (D-18, ma_ha_screen_times_ok). */
function offAllowed(dim: number, off: number): boolean {
  return dim === 0 || off === 0 || off > dim;
}

/* The next later Off option after a Dim change, or never (0). */
function nextOff(dim: number): number {
  return SCREEN_OFF_S.find((v) => v !== 0 && v > dim) ?? 0;
}

type TestBanner = { kind: 'success' | 'warning' | 'error'; message: string };

const BLANK: HaSettings = {
  url_local: '',
  url_remote: '',
  active: 'local',
  token_set: false,
  pipeline: '',
  sensitivity: 'default',
  brain: 'auto',
  brain_agent: '',
  allow_locks: false,
  allow_alarm: false,
  allow_covers: false,
  allow_scripts: false,
  llm_key_set: false,
  llm_provider: '',
  presence_mode: 'off',
  presence_clear_s: PRESENCE_CLEAR_DEFAULT_S,
  presence_occupied_entity: PRESENCE_OCC_DEFAULT,
  presence_control_entity: '',
  presence_state: 'off',
  screen_dim_s: SCREEN_DIM_DEFAULT_S,
  screen_off_s: SCREEN_OFF_DEFAULT_S,
  satellite_state: 'off',
  satellite_entity: '',
  satellite_discovered: '',
};

/* The brain select holds one string: a plain brain name, or ha:<agent id> for a listed agent. */
const HA_PREFIX = 'ha:';

export const HaPage: Component = () => {
  const [base, setBase] = createSignal<HaSettings>(BLANK);
  const [form, setForm] = createStore<HaForm>({
    url_local: '',
    url_remote: '',
    active: 'local',
    token: '',
    pipeline: '',
    sensitivity: 'default',
    brain: 'auto',
    brain_agent: '',
    allow_locks: false,
    allow_alarm: false,
    allow_covers: false,
    allow_scripts: false,
    presence_mode: 'off',
    presence_clear_s: PRESENCE_CLEAR_DEFAULT_S,
    presence_occupied_entity: PRESENCE_OCC_DEFAULT,
    presence_control_entity: '',
    screen_dim_s: SCREEN_DIM_DEFAULT_S,
    screen_off_s: SCREEN_OFF_DEFAULT_S,
    satellite_entity: '',
  });
  const [loading, setLoading] = createSignal(true);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);
  // Which address Test connection tests: the one last edited or selected.
  const [testTarget, setTestTarget] = createSignal<HaSlot>('local');

  // Mode picked in the select while still Off, waiting for the consent dialog (D-19).
  const [consentOpen, setConsentOpen] = createSignal(false);
  const [pendingMode, setPendingMode] = createSignal<HaPresenceMode>('on');

  const applyBase = (settings: HaSettings) => {
    setBase(settings);
    setTestTarget(settings.active);
    setForm({
      url_local: settings.url_local,
      url_remote: settings.url_remote,
      active: settings.active,
      token: '',
      pipeline: settings.pipeline,
      sensitivity: settings.sensitivity,
      brain: settings.brain,
      brain_agent: settings.brain_agent,
      allow_locks: settings.allow_locks,
      allow_alarm: settings.allow_alarm,
      allow_covers: settings.allow_covers,
      allow_scripts: settings.allow_scripts,
      presence_mode: settings.presence_mode,
      presence_clear_s: settings.presence_clear_s,
      presence_occupied_entity: settings.presence_occupied_entity,
      presence_control_entity: settings.presence_control_entity,
      screen_dim_s: settings.screen_dim_s,
      screen_off_s: settings.screen_off_s,
      satellite_entity: settings.satellite_entity,
    });
    setConsentOpen(false);
  };

  const load = async () => {
    setError(null);
    setLoading(true);
    try {
      applyBase(await fetchHa());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  };

  onMount(() => {
    void load();
  });

  // The agent id only counts while Home Assistant is the chosen brain.
  const brainDirty = () =>
    form.brain !== base().brain || (form.brain === 'ha' && form.brain_agent !== base().brain_agent);
  // Only these fields make the device reconnect to Home Assistant (ma_ha_cfg connection_changed).
  const connectionDirty = () =>
    form.url_local !== base().url_local ||
    form.url_remote !== base().url_remote ||
    form.active !== base().active ||
    form.token !== '' ||
    form.pipeline !== base().pipeline ||
    form.sensitivity !== base().sensitivity;

  // Fields shown only in some modes count only while shown, so Save never silently drops a change.
  const presOn = () => form.presence_mode !== 'off';
  const presHa = () => form.presence_mode === 'ha';
  const presenceDirty = () =>
    form.presence_mode !== base().presence_mode ||
    (presOn() &&
      (form.presence_clear_s !== base().presence_clear_s ||
        form.presence_occupied_entity.trim() !== base().presence_occupied_entity)) ||
    (presHa() && form.presence_control_entity.trim() !== base().presence_control_entity);
  const screenDirty = () =>
    form.screen_dim_s !== base().screen_dim_s || form.screen_off_s !== base().screen_off_s;
  const satDirty = () => form.satellite_entity.trim() !== base().satellite_entity;
  // A visible field with a bad entity id blocks Save until fixed.
  const occBad = () => presOn() && entityBad(form.presence_occupied_entity, OCC_DOMAINS);
  const ctlBad = () => presHa() && entityBad(form.presence_control_entity, CTL_DOMAINS);
  const satBad = () => entityBad(form.satellite_entity, SAT_DOMAINS);
  const anyEntityBad = () => occBad() || ctlBad() || satBad();

  const dirty = createMemo(
    () =>
      form.url_local !== base().url_local ||
      form.url_remote !== base().url_remote ||
      form.active !== base().active ||
      form.token !== '' ||
      form.pipeline !== base().pipeline ||
      form.sensitivity !== base().sensitivity ||
      brainDirty() ||
      form.allow_locks !== base().allow_locks ||
      form.allow_alarm !== base().allow_alarm ||
      form.allow_covers !== base().allow_covers ||
      form.allow_scripts !== base().allow_scripts ||
      presenceDirty() ||
      screenDirty() ||
      satDirty(),
  );
  useDirtyTracker('ha', dirty);

  const discard = () => applyBase(base());

  /* CR-01: the device keeps the saved token only for the origins of the two saved addresses. A
   * save that sets an address of any other origin without a new token would clear it, so ask for
   * the token first. Switching which address is active never asks: no address changes. */
  const isNewOrigin = (address: string) =>
    address.trim() !== '' &&
    !sameOrigin(address, base().url_local) &&
    !sameOrigin(address, base().url_remote);
  const needsToken = () =>
    !loading() &&
    base().token_set &&
    form.token.trim() === '' &&
    ((form.url_local !== base().url_local && isNewOrigin(form.url_local)) ||
      (form.url_remote !== base().url_remote && isNewOrigin(form.url_remote)));

  const handleSave = async () => {
    if (saving() || loading()) return;
    if (needsToken()) {
      setError(t('haTokenNeededForUrl') as string);
      return;
    }
    const patch: HaPatch = {};
    if (form.url_local !== base().url_local) patch.url_local = form.url_local.trim();
    if (form.url_remote !== base().url_remote) patch.url_remote = form.url_remote.trim();
    if (form.active !== base().active) patch.active = form.active;
    if (form.token !== '') patch.token = form.token.trim();
    if (form.pipeline !== base().pipeline) patch.pipeline = form.pipeline;
    if (form.sensitivity !== base().sensitivity) patch.sensitivity = form.sensitivity;
    if (brainDirty()) {
      patch.brain = form.brain;
      if (form.brain === 'ha') patch.brain_agent = form.brain_agent;
    }
    if (form.allow_locks !== base().allow_locks) patch.allow_locks = form.allow_locks;
    if (form.allow_alarm !== base().allow_alarm) patch.allow_alarm = form.allow_alarm;
    if (form.allow_covers !== base().allow_covers) patch.allow_covers = form.allow_covers;
    if (form.allow_scripts !== base().allow_scripts) patch.allow_scripts = form.allow_scripts;
    if (anyEntityBad()) return;
    if (form.presence_mode !== base().presence_mode) patch.presence_mode = form.presence_mode;
    if (presOn() && form.presence_clear_s !== base().presence_clear_s) {
      patch.presence_clear_s = form.presence_clear_s;
    }
    if (presOn() && form.presence_occupied_entity.trim() !== base().presence_occupied_entity) {
      patch.presence_occupied_entity = form.presence_occupied_entity.trim();
    }
    if (presHa() && form.presence_control_entity.trim() !== base().presence_control_entity) {
      patch.presence_control_entity = form.presence_control_entity.trim();
    }
    if (form.screen_dim_s !== base().screen_dim_s) patch.screen_dim_s = form.screen_dim_s;
    if (form.screen_off_s !== base().screen_off_s) patch.screen_off_s = form.screen_off_s;
    if (satDirty()) patch.satellite_entity = form.satellite_entity.trim();
    if (Object.keys(patch).length === 0) return;
    setSaving(true);
    setError(null);
    try {
      await saveHa(patch);
      applyBase(await fetchHa());
      pushToast(t('haSavedToast') as string, 'success');
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  /* Test connection (CFG-02) and the pipeline picker (CFG-03, D-15). */
  const [testing, setTesting] = createSignal(false);
  const [banner, setBanner] = createSignal<TestBanner | null>(null);
  const [adminWarn, setAdminWarn] = createSignal(false);
  const [pipelines, setPipelines] = createSignal<HaPipeline[] | null>(null);
  // Conversation agents of the last successful test; null until one lists them.
  const [agents, setAgents] = createSignal<HaAgent[] | null>(null);
  let pollTimer: number | undefined;
  let testRun = 0;

  onCleanup(() => {
    testRun += 1;
    if (pollTimer !== undefined) window.clearTimeout(pollTimer);
  });

  const testUrl = () => (testTarget() === 'remote' ? form.url_remote : form.url_local);

  const causeMessage = (cause: string, status: number): string => {
    const key = CAUSE_KEYS[cause] ?? 'haCauseUnknown';
    return fill(t(key as keyof Dict) as string, {
      host: hostOf(testUrl()),
      status: String(status),
    });
  };

  const finishTest = (result: HaTestResult | null, cause: string) => {
    setTesting(false);
    if (result && result.ok && cause === 'ok') {
      const n = result.pipelines.length;
      const key = n === 1 ? 'haTestOkOne' : 'haTestOkMany';
      setBanner({
        kind: 'success',
        message: fill(t(key as keyof Dict) as string, {
          version: result.ha_version,
          n: String(n),
        }),
      });
      setAdminWarn(result.admin);
      setPipelines(result.pipelines);
      setAgents(result.agents_ok ? result.agents : null);
      // Keep the stored pipeline selected when it is still listed, else fall back to preferred.
      if (form.pipeline !== '' && !result.pipelines.some((p) => p.id === form.pipeline)) {
        setForm('pipeline', '');
      }
      return;
    }
    setPipelines(null);
    setAgents(null);
    setAdminWarn(result?.admin === true && cause === 'no_pipeline');
    setBanner({
      kind: cause === 'no_pipeline' ? 'warning' : 'error',
      message: causeMessage(cause, result?.http_status ?? 0),
    });
  };

  const handleTest = async () => {
    if (testing()) return;
    const run = ++testRun;
    setTesting(true);
    setBanner(null);
    setAdminWarn(false);
    setPipelines(null);
    setAgents(null);
    try {
      const started = await startHaTest({ url: testUrl().trim(), token: form.token.trim() });
      if (run !== testRun) return;
      if (started === 'busy') {
        finishTest(null, 'busy');
        return;
      }
    } catch (err) {
      if (run !== testRun) return;
      // The device answers 400 with {"error":"url_invalid"} or {"error":"no_token"}.
      const name = (err as Error).message;
      finishTest(null, name in CAUSE_KEYS ? name : 'unknown');
      return;
    }
    const deadline = Date.now() + TEST_DEADLINE_MS;
    const poll = async () => {
      if (run !== testRun) return;
      let result: HaTestResult | null = null;
      try {
        result = await fetchHaTest();
      } catch {
        result = null; // transient: keep polling until the deadline
      }
      if (run !== testRun) return;
      if (result && result.state === 'done') {
        finishTest(result, result.ok ? 'ok' : result.cause);
        return;
      }
      if (Date.now() >= deadline) {
        finishTest(null, 'timeout');
        return;
      }
      pollTimer = window.setTimeout(() => void poll(), POLL_MS);
    };
    pollTimer = window.setTimeout(() => void poll(), POLL_MS);
  };

  const pipelineChoices = () => pipelines() ?? [];
  const pipelineReady = () => !testing() && pipelines() !== null;
  // The select only re-applies `value` when it changes; reading the list here re-applies it
  // after the options are rendered.
  const pipelineValue = () => (pipelines() === null ? '' : form.pipeline);

  const listedAgents = () => agents() ?? [];
  // Agent ids the select must still show although the last test did not list them: the saved
  // one and the one picked now, each as "{name} (not listed)".
  const unlistedAgentIds = () => {
    const ids: string[] = [];
    const add = (brain: HaBrain, id: string) => {
      if (brain === 'ha' && !ids.includes(id) && !listedAgents().some((a) => a.id === id)) {
        ids.push(id);
      }
    };
    add(base().brain, base().brain_agent);
    add(form.brain, form.brain_agent);
    return ids;
  };
  const unlistedLabel = (id: string) =>
    fill(t('haBrainNotListed') as string, { name: id === '' ? (t('haBrainHaGroup') as string) : id });
  const brainValue = () => {
    void agents(); // re-apply the value after the options are rendered
    return form.brain === 'ha' ? HA_PREFIX + form.brain_agent : form.brain;
  };
  const brainTitle = () => {
    if (form.brain !== 'ha') return undefined;
    return listedAgents().find((a) => a.id === form.brain_agent)?.name ?? form.brain_agent;
  };
  const brainChoiceHint = () => {
    switch (form.brain) {
      case 'claw':
        return t('haBrainClawHint') as string;
      case 'ha':
        return t('haBrainHaHint') as string;
      case 'off':
        return t('haBrainOffHint') as string;
      default:
        return t('haBrainAutoHint') as string;
    }
  };
  const brainListHint = () => {
    const list = agents();
    if (list === null) return t('haBrainListHint') as string;
    return list.length === 0 ? (t('haBrainNoAi') as string) : '';
  };
  // The warning follows the switches as shown, saved or not.
  const anySafetyOn = () =>
    form.allow_locks || form.allow_alarm || form.allow_covers || form.allow_scripts;
  const noKeyWarn = () => !loading() && form.brain === 'claw' && !base().llm_key_set;
  const trialWarn = () => !loading() && base().llm_provider === 'trial';

  const handleBrain = (value: string) => {
    if (value.startsWith(HA_PREFIX)) {
      setForm('brain', 'ha');
      setForm('brain_agent', value.slice(HA_PREFIX.length));
      return;
    }
    setForm('brain', value === 'claw' || value === 'off' ? value : 'auto');
  };

  /* Presence mode (D-19): leaving Off always asks first. Cancel keeps the select on its value. */
  const handlePresenceMode = (select: HTMLSelectElement) => {
    const next: HaPresenceMode =
      select.value === 'on' || select.value === 'ha' ? select.value : 'off';
    if (form.presence_mode === 'off' && next !== 'off') {
      select.value = form.presence_mode; // stays Off until the user agrees
      setPendingMode(next);
      setConsentOpen(true);
      return;
    }
    setForm('presence_mode', next);
  };
  const consentYes = () => {
    setForm('presence_mode', pendingMode());
    setConsentOpen(false);
  };
  const presenceHint = () => {
    switch (form.presence_mode) {
      case 'on':
        return t('haPresenceOnHint') as string;
      case 'ha':
        return t('haPresenceHaHint') as string;
      default:
        return t('haPresenceOffHint') as string;
    }
  };
  const noCtlWarn = () => !loading() && presHa() && form.presence_control_entity.trim() === '';
  const entityErr = (bad: boolean) => (bad ? (t('haPresenceEntityBad') as string) : undefined);

  /* Screen times (D-18): changing Dim past Off moves Off to the next later option. */
  const handleDim = (value: string) => {
    const dim = Number(value);
    setForm('screen_dim_s', dim);
    if (!offAllowed(dim, form.screen_off_s)) setForm('screen_off_s', nextOff(dim));
  };
  const timeLabel = (map: Record<number, keyof Dict>, v: number) =>
    t(map[v] ?? 'haScreenNever') as string;

  const satStatusKey = (): keyof Dict => {
    switch (base().satellite_state) {
      case 'added':
        return 'haSatAdded';
      case 'waiting':
        return 'haSatWaiting';
      default:
        return 'haSatOff';
    }
  };
  const satEntityHint = () =>
    base().satellite_discovered !== ''
      ? fill(t('haSatFound') as string, { id: base().satellite_discovered })
      : (t('haSatEntityHint') as string);

  const notConfigured = () =>
    !loading() && base().url_local === '' && base().url_remote === '' && !base().token_set;
  const activeEmpty = () =>
    !loading() && (form.active === 'remote' ? form.url_remote : form.url_local).trim() === '';
  const testWhich = () =>
    (testTarget() === 'remote' ? t('haTestWhichRemote') : t('haTestWhichLocal')) as string;

  return (
    <TabShell>
      <PageHeader title={t('navHa') as string} description={t('haDesc') as string} />
      <Show when={error()}>
        <div class="px-5 pt-4">
          <Banner kind="error" message={error() ?? undefined} />
        </div>
      </Show>
      <Show when={notConfigured()}>
        <div class="px-5 pt-4">
          <div class="flex flex-col gap-1">
            <h3 class="m-0 text-[0.9rem] font-semibold text-[var(--color-text-primary)]">
              {t('haEmptyTitle')}
            </h3>
            <p class="m-0 text-[0.85rem] text-[var(--color-text-muted)]">{t('haEmptyBody')}</p>
          </div>
        </div>
      </Show>
      <div class="divide-y divide-[var(--color-border-subtle)] mt-2">
        <StaticConfigBlock title={t('haConnection') as string}>
          <div class="grid gap-3 pt-2">
            <TextInput
              type="url"
              label={t('haLocalLabel')}
              placeholder={t('haLocalPlaceholder') as string}
              hint={t('haLocalHint')}
              inputClass="overflow-x-auto text-ellipsis"
              value={form.url_local}
              disabled={loading()}
              onFocus={() => setTestTarget('local')}
              onInput={(event) => {
                setTestTarget('local');
                setForm('url_local', event.currentTarget.value);
              }}
            />
            <TextInput
              type="url"
              label={t('haRemoteLabel')}
              placeholder={t('haRemotePlaceholder') as string}
              hint={t('haRemoteHint')}
              inputClass="overflow-x-auto text-ellipsis"
              value={form.url_remote}
              disabled={loading()}
              onFocus={() => setTestTarget('remote')}
              onInput={(event) => {
                setTestTarget('remote');
                setForm('url_remote', event.currentTarget.value);
              }}
            />
            <SelectInput
              label={t('haActiveLabel')}
              hint={t('haActiveHint')}
              value={form.active}
              disabled={loading()}
              onChange={(event) => {
                const next: HaSlot = event.currentTarget.value === 'remote' ? 'remote' : 'local';
                setForm('active', next);
                setTestTarget(next);
              }}
            >
              <option value="local">{t('haActiveLocal')}</option>
              <option value="remote">{t('haActiveRemote')}</option>
            </SelectInput>
            <Show when={activeEmpty()}>
              <Banner kind="warning" message={t('haActiveEmpty') as string} />
            </Show>
            <TextInput
              type="password"
              label={t('haTokenLabel')}
              placeholder={
                (base().token_set ? t('haTokenPlaceholderSet') : t('haTokenPlaceholderNew')) as string
              }
              hint={
                <>
                  <span
                    class={
                      base().token_set
                        ? 'font-medium text-[var(--color-green)]'
                        : 'font-medium text-[var(--color-text-muted)]'
                    }
                  >
                    {base().token_set ? t('haTokenSaved') : t('haNoToken')}
                  </span>
                  {' · '}
                  {t('haTokenHint')}
                </>
              }
              value={form.token}
              disabled={loading()}
              onInput={(event) => setForm('token', event.currentTarget.value)}
            />
            <Show when={needsToken()}>
              <Banner kind="warning" message={t('haTokenNeededForUrl') as string} />
            </Show>
            <div class="flex flex-col gap-2">
              <div class="flex flex-wrap items-center gap-3">
                <Button
                  variant="secondary"
                  disabled={testing() || loading()}
                  onClick={() => void handleTest()}
                >
                  {testing() ? t('haTesting') : t('haTestBtn')}
                </Button>
                <small class="text-[0.72rem] leading-snug text-[var(--color-text-secondary)]/85">
                  {fill(t('haTestHint') as string, { which: testWhich() })}
                </small>
              </div>
              <Show when={testing()}>
                <Banner kind="info" message={t('haTestContacting') as string} />
              </Show>
              <Show when={banner()}>
                {(b) => <Banner kind={b().kind} message={b().message} />}
              </Show>
              <Show when={adminWarn()}>
                <Banner kind="warning" message={t('haAdminWarning') as string} />
              </Show>
            </div>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haVoice') as string}>
          <div class="grid gap-3 pt-2">
            <SelectInput
              label={t('haPipelineLabel')}
              hint={t('haPipelineHint')}
              inputClass="truncate"
              value={pipelineValue()}
              disabled={!pipelineReady()}
              title={
                form.pipeline
                  ? pipelineChoices().find((p) => p.id === form.pipeline)?.name
                  : undefined
              }
              onChange={(event) => setForm('pipeline', event.currentTarget.value)}
            >
              <Show
                when={pipelineReady()}
                fallback={
                  <option value="">
                    {testing() ? t('haPipelineLoading') : t('haPipelineDisabled')}
                  </option>
                }
              >
                <option value="">{t('haPipelinePreferred')}</option>
                <For each={pipelineChoices()}>
                  {(p) => (
                    <option value={p.id} title={p.name}>
                      {p.name}
                    </option>
                  )}
                </For>
              </Show>
            </SelectInput>
            <SelectInput
              label={t('haSensitivityLabel')}
              hint={t('haSensitivityHint')}
              value={form.sensitivity}
              disabled={loading()}
              onChange={(event) =>
                setForm('sensitivity', event.currentTarget.value === 'quick' ? 'quick' : 'default')
              }
            >
              <option value="default">{t('haSensitivityDefault')}</option>
              <option value="quick">{t('haSensitivityQuick')}</option>
            </SelectInput>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haBrainBlock') as string}>
          <div class="grid gap-3 pt-2">
            <p class="m-0 text-[0.8rem] text-[var(--color-text-secondary)]">{t('haBrainHint')}</p>
            <SelectInput
              label={t('haBrainLabel')}
              hint={brainChoiceHint()}
              inputClass="truncate"
              value={brainValue()}
              disabled={loading()}
              title={brainTitle()}
              onChange={(event) => handleBrain(event.currentTarget.value)}
            >
              <option value="auto">{t('haBrainAuto')}</option>
              <option value="claw">{t('haBrainClaw')}</option>
              <Show when={listedAgents().length > 0 || unlistedAgentIds().length > 0}>
                <optgroup label={t('haBrainHaGroup') as string}>
                  <For each={listedAgents()}>
                    {(a) => (
                      <option value={HA_PREFIX + a.id} title={a.name}>
                        {a.name}
                      </option>
                    )}
                  </For>
                  <For each={unlistedAgentIds()}>
                    {(id) => (
                      <option value={HA_PREFIX + id} title={id}>
                        {unlistedLabel(id)}
                      </option>
                    )}
                  </For>
                </optgroup>
              </Show>
              <option value="off">{t('haBrainOff')}</option>
            </SelectInput>
            <Show when={brainListHint()}>
              <small class="text-[0.72rem] leading-snug text-[var(--color-text-secondary)]/85">
                {brainListHint()}
              </small>
            </Show>
            <Show when={noKeyWarn()}>
              <Banner kind="warning" message={t('haBrainNoKey') as string} />
            </Show>
            <Show when={trialWarn()}>
              <Banner kind="warning" message={t('haBrainTrial') as string} />
            </Show>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haSafetyBlock') as string}>
          <div class="grid gap-3 pt-2">
            <Banner kind="info" message={t('haSafetyNote') as string} />
            <Switch
              checked={form.allow_locks}
              disabled={loading()}
              label={t('haSafetyLocks') as string}
              hint={t('haSafetyLocksHint') as string}
              onChange={(v) => setForm('allow_locks', v)}
            />
            <Switch
              checked={form.allow_alarm}
              disabled={loading()}
              label={t('haSafetyAlarm') as string}
              hint={t('haSafetyAlarmHint') as string}
              onChange={(v) => setForm('allow_alarm', v)}
            />
            <Switch
              checked={form.allow_covers}
              disabled={loading()}
              label={t('haSafetyCovers') as string}
              hint={t('haSafetyCoversHint') as string}
              onChange={(v) => setForm('allow_covers', v)}
            />
            <Switch
              checked={form.allow_scripts}
              disabled={loading()}
              label={t('haSafetyScripts') as string}
              hint={t('haSafetyScriptsHint') as string}
              onChange={(v) => setForm('allow_scripts', v)}
            />
            <Show when={anySafetyOn()}>
              <Banner kind="warning" message={t('haSafetyOnWarn') as string} />
            </Show>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haPresenceBlock') as string}>
          <div class="grid gap-3 pt-2">
            <SelectInput
              label={t('haPresenceMode')}
              hint={presenceHint()}
              value={form.presence_mode}
              disabled={loading()}
              onChange={(event) => handlePresenceMode(event.currentTarget)}
            >
              <option value="off">{t('haPresenceOff')}</option>
              <option value="on">{t('haPresenceOn')}</option>
              <option value="ha">{t('haPresenceHa')}</option>
            </SelectInput>
            <Show when={presOn()}>
              <Banner kind="info" message={t('haPresencePrivacy') as string} />
              <SelectInput
                label={t('haPresenceClear')}
                hint={t('haPresenceClearHint')}
                value={String(form.presence_clear_s)}
                disabled={loading()}
                onChange={(event) => setForm('presence_clear_s', Number(event.currentTarget.value))}
              >
                <For each={PRESENCE_CLEAR_S}>
                  {(v) => <option value={String(v)}>{timeLabel(PRESENCE_CLEAR_KEYS, v)}</option>}
                </For>
              </SelectInput>
              <TextInput
                label={t('haPresenceOccEntity')}
                hint={t('haPresenceOccHint')}
                error={entityErr(occBad())}
                placeholder={PRESENCE_OCC_DEFAULT}
                inputClass="overflow-x-auto text-ellipsis"
                value={form.presence_occupied_entity}
                disabled={loading()}
                onInput={(event) => setForm('presence_occupied_entity', event.currentTarget.value)}
              />
            </Show>
            <Show when={presHa()}>
              <TextInput
                label={t('haPresenceCtlEntity')}
                hint={t('haPresenceCtlHint')}
                error={entityErr(ctlBad())}
                placeholder="input_boolean.mosaico_camera"
                inputClass="overflow-x-auto text-ellipsis"
                value={form.presence_control_entity}
                disabled={loading()}
                onInput={(event) => setForm('presence_control_entity', event.currentTarget.value)}
              />
              <Show when={noCtlWarn()}>
                <Banner kind="warning" message={t('haPresenceNoCtl') as string} />
              </Show>
            </Show>
            <Show when={!loading()}>
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[0.8rem] font-medium text-[var(--color-text-secondary)]">
                  {t('haPresenceStatus')}
                </span>
                <span class="rounded-[var(--radius-sm)] border border-[var(--color-border-subtle)] px-2 py-0.5 text-[0.8rem] text-[var(--color-text-primary)]">
                  {t(PRESENCE_STATUS_KEYS[base().presence_state] ?? 'haPresenceStOff')}
                </span>
              </div>
            </Show>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haScreenBlock') as string}>
          <div class="grid gap-3 pt-2">
            <SelectInput
              label={t('haScreenDim')}
              hint={t('haScreenDimHint')}
              value={String(form.screen_dim_s)}
              disabled={loading()}
              onChange={(event) => handleDim(event.currentTarget.value)}
            >
              <For each={SCREEN_DIM_S}>
                {(v) => <option value={String(v)}>{timeLabel(SCREEN_TIME_KEYS, v)}</option>}
              </For>
            </SelectInput>
            <SelectInput
              label={t('haScreenOff')}
              hint={t('haScreenOffHint')}
              value={String(form.screen_off_s)}
              disabled={loading()}
              onChange={(event) => setForm('screen_off_s', Number(event.currentTarget.value))}
            >
              <For each={SCREEN_OFF_S}>
                {(v) => (
                  <option value={String(v)} disabled={!offAllowed(form.screen_dim_s, v)}>
                    {timeLabel(SCREEN_TIME_KEYS, v)}
                  </option>
                )}
              </For>
            </SelectInput>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haSatBlock') as string}>
          <div class="grid gap-3 pt-2">
            <Show when={!loading()}>
              <p class="m-0 text-[0.85rem] font-medium text-[var(--color-text-primary)]">
                {t(satStatusKey())}
              </p>
            </Show>
            <p class="m-0 text-[0.8rem] text-[var(--color-text-secondary)]">{t('haSatHint')}</p>
            <TextInput
              label={t('haSatEntity')}
              hint={satEntityHint()}
              error={entityErr(satBad())}
              placeholder="assist_satellite.mosaico"
              inputClass="overflow-x-auto text-ellipsis"
              value={form.satellite_entity}
              disabled={loading()}
              onInput={(event) => setForm('satellite_entity', event.currentTarget.value)}
            />
          </div>
        </StaticConfigBlock>
      </div>
      <Modal
        open={consentOpen()}
        onClose={() => setConsentOpen(false)}
        title={t('haPresenceModalTitle')}
        widthClass="w-full max-w-md"
        actions={
          <>
            <Button variant="secondary" onClick={() => setConsentOpen(false)}>
              {t('haPresenceModalCancel')}
            </Button>
            <Button variant="primary" onClick={consentYes}>
              {t('haPresenceModalOk')}
            </Button>
          </>
        }
      >
        <p class="m-0 px-5 pb-4 text-[0.85rem] leading-relaxed text-[var(--color-text-secondary)]">
          {t('haPresenceModalBody')} {t('haPresenceModalDevice')}
        </p>
      </Modal>
      <SavePanel
        dirty={dirty()}
        saving={saving()}
        onSave={() => handleSave().catch(() => undefined)}
        onDiscard={discard}
        note={connectionDirty() ? (t('haSaveNote') as string) : undefined}
        saveLabel={t('haSaveBtn') as string}
        discardLabel={t('haDiscardBtn') as string}
        saveDisabled={anyEntityBad()}
      />
    </TabShell>
  );
};
