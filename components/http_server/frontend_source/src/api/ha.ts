/* Home Assistant settings and Test connection (plans 02-06 and 02-12).
 * The device never returns the token: GET /api/ha carries token_set only. */

export type HaSensitivity = 'default' | 'quick';

export type HaSlot = 'local' | 'remote';

/* Who answers a request Home Assistant has no command for (plan 03-04 wire values). */
export type HaBrain = 'auto' | 'claw' | 'ha' | 'off';

export type HaAgent = { id: string; name: string };

/* Presence (plan 04-06 wire values): off, always on, or on only while Home Assistant says so. */
export type HaPresenceMode = 'off' | 'on' | 'ha';

/* What the device reports about the camera; read-only. */
export type HaPresenceState = 'off' | 'wait' | 'clear' | 'occupied' | 'nocam' | 'error' | 'ask' | 'denied';

export type HaSatelliteState = 'off' | 'waiting' | 'added';

/* Allowed values, the same sets the device accepts (ma_ha_cfg.h). 0 means never. */
export const PRESENCE_CLEAR_S = [30, 60, 120, 300, 600] as const;
export const SCREEN_DIM_S = [30, 60, 120, 300, 600, 0] as const;
export const SCREEN_OFF_S = [300, 600, 1800, 3600, 0] as const;
export const PRESENCE_CLEAR_DEFAULT_S = 120;
export const SCREEN_DIM_DEFAULT_S = 120;
export const SCREEN_OFF_DEFAULT_S = 600;
export const PRESENCE_OCC_DEFAULT = 'input_boolean.mosaico_occupied';

/* Two saved addresses and one token bound to both. `active` is the address the device uses. */
export type HaSettings = {
  url_local: string;
  url_remote: string;
  active: HaSlot;
  token_set: boolean;
  pipeline: string;
  sensitivity: HaSensitivity;
  brain: HaBrain;
  brain_agent: string;
  allow_locks: boolean;
  allow_alarm: boolean;
  allow_covers: boolean;
  allow_scripts: boolean;
  /* Presence and provider of the LLM key only; the key itself is never served. */
  llm_key_set: boolean;
  llm_provider: string;
  presence_mode: HaPresenceMode;
  presence_clear_s: number;
  presence_occupied_entity: string;
  presence_control_entity: string;
  /* Typed for the wire only: the pause strategy is never shown, edited or sent by the page. */
  presence_pause?: 'stop' | 'hold';
  presence_state: HaPresenceState;
  screen_dim_s: number;
  screen_off_s: number;
  satellite_state: HaSatelliteState;
  satellite_entity: string;
  /* The assist_satellite entity the device found by itself; empty when none yet. */
  satellite_discovered: string;
};

export type HaPatch = {
  url_local?: string;
  url_remote?: string;
  active?: HaSlot;
  token?: string;
  pipeline?: string;
  sensitivity?: HaSensitivity;
  brain?: HaBrain;
  brain_agent?: string;
  allow_locks?: boolean;
  allow_alarm?: boolean;
  allow_covers?: boolean;
  allow_scripts?: boolean;
  presence_mode?: HaPresenceMode;
  presence_clear_s?: number;
  presence_occupied_entity?: string;
  presence_control_entity?: string;
  screen_dim_s?: number;
  screen_off_s?: number;
  satellite_entity?: string;
};

export type HaPipeline = { id: string; name: string };

export type HaTestState = 'idle' | 'running' | 'done';

export type HaTestResult = {
  state: HaTestState;
  ok: boolean;
  cause: string;
  http_status: number;
  ha_version: string;
  admin: boolean;
  pipelines: HaPipeline[];
  preferred: string;
  agents: HaAgent[];
  /* True only when the device listed the agents in this test; false means unknown, not none. */
  agents_ok: boolean;
};

function brainOf(value: unknown): HaBrain {
  return value === 'claw' || value === 'ha' || value === 'off' ? value : 'auto';
}

function presenceModeOf(value: unknown): HaPresenceMode {
  return value === 'on' || value === 'ha' ? value : 'off';
}

function presenceStateOf(value: unknown): HaPresenceState {
  return value === 'wait' ||
    value === 'clear' ||
    value === 'occupied' ||
    value === 'nocam' ||
    value === 'error' ||
    value === 'ask' ||
    value === 'denied'
    ? value
    : 'off';
}

function satelliteStateOf(value: unknown): HaSatelliteState {
  return value === 'waiting' || value === 'added' ? value : 'off';
}

/* A number from the device when it is one of the allowed values, else the default. */
function pick(value: unknown, allowed: readonly number[], fallback: number): number {
  return typeof value === 'number' && allowed.includes(value) ? value : fallback;
}

async function errorFrom(response: Response, fallback: string): Promise<Error> {
  let text = '';
  try {
    text = await response.text();
  } catch {
    /* ignore */
  }
  if (text) {
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed === 'object' && typeof parsed.error === 'string') {
        return new Error(parsed.error);
      }
    } catch {
      /* not JSON */
    }
  }
  return new Error(fallback);
}

export async function fetchHa(): Promise<HaSettings> {
  const response = await fetch('/api/ha', { cache: 'no-store', signal: AbortSignal.timeout(10000) });
  if (!response.ok) throw await errorFrom(response, 'Failed to load Home Assistant settings');
  const data = (await response.json()) as Partial<HaSettings>;
  return {
    url_local: typeof data.url_local === 'string' ? data.url_local : '',
    url_remote: typeof data.url_remote === 'string' ? data.url_remote : '',
    active: data.active === 'remote' ? 'remote' : 'local',
    token_set: data.token_set === true,
    pipeline: typeof data.pipeline === 'string' ? data.pipeline : '',
    sensitivity: data.sensitivity === 'quick' ? 'quick' : 'default',
    brain: brainOf(data.brain),
    brain_agent: typeof data.brain_agent === 'string' ? data.brain_agent : '',
    allow_locks: data.allow_locks === true,
    allow_alarm: data.allow_alarm === true,
    allow_covers: data.allow_covers === true,
    allow_scripts: data.allow_scripts === true,
    llm_key_set: data.llm_key_set === true,
    llm_provider: typeof data.llm_provider === 'string' ? data.llm_provider : '',
    presence_mode: presenceModeOf(data.presence_mode),
    presence_clear_s: pick(data.presence_clear_s, PRESENCE_CLEAR_S, PRESENCE_CLEAR_DEFAULT_S),
    presence_occupied_entity:
      typeof data.presence_occupied_entity === 'string' ? data.presence_occupied_entity : '',
    presence_control_entity:
      typeof data.presence_control_entity === 'string' ? data.presence_control_entity : '',
    presence_pause: data.presence_pause === 'hold' ? 'hold' : 'stop',
    presence_state: presenceStateOf(data.presence_state),
    screen_dim_s: pick(data.screen_dim_s, SCREEN_DIM_S, SCREEN_DIM_DEFAULT_S),
    screen_off_s: pick(data.screen_off_s, SCREEN_OFF_S, SCREEN_OFF_DEFAULT_S),
    satellite_state: satelliteStateOf(data.satellite_state),
    satellite_entity: typeof data.satellite_entity === 'string' ? data.satellite_entity : '',
    satellite_discovered:
      typeof data.satellite_discovered === 'string' ? data.satellite_discovered : '',
  };
}

export async function saveHa(patch: HaPatch): Promise<void> {
  const response = await fetch('/api/ha', {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) throw await errorFrom(response, 'Failed to save Home Assistant settings');
}

/** Starts a test. Resolves 'started' (202) or 'busy' (409); throws on a rejected body (400). */
export async function startHaTest(body: { url: string; token: string }): Promise<'started' | 'busy'> {
  const response = await fetch('/api/ha/test', {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(10000),
  });
  if (response.status === 409) return 'busy';
  if (!response.ok) throw await errorFrom(response, 'Failed to start the connection test');
  return 'started';
}

export async function fetchHaTest(): Promise<HaTestResult> {
  const response = await fetch('/api/ha/test', {
    cache: 'no-store',
    signal: AbortSignal.timeout(5000),
  });
  if (!response.ok) throw await errorFrom(response, 'Failed to read the connection test');
  const data = (await response.json()) as Partial<HaTestResult>;
  const state: HaTestState =
    data.state === 'running' || data.state === 'done' ? data.state : 'idle';
  return {
    state,
    ok: data.ok === true,
    cause: typeof data.cause === 'string' ? data.cause : '',
    http_status: typeof data.http_status === 'number' ? data.http_status : 0,
    ha_version: typeof data.ha_version === 'string' ? data.ha_version : '',
    admin: data.admin === true,
    pipelines: Array.isArray(data.pipelines)
      ? data.pipelines.filter(
          (p): p is HaPipeline => !!p && typeof p.id === 'string' && typeof p.name === 'string',
        )
      : [],
    preferred: typeof data.preferred === 'string' ? data.preferred : '',
    agents: Array.isArray(data.agents)
      ? data.agents.filter(
          (a): a is HaAgent => !!a && typeof a.id === 'string' && typeof a.name === 'string',
        )
      : [],
    agents_ok: data.agents_ok === true,
  };
}
