/* Home Assistant settings and Test connection (plans 02-06 and 02-12).
 * The device never returns the token: GET /api/ha carries token_set only. */

export type HaSensitivity = 'default' | 'quick';

export type HaSlot = 'local' | 'remote';

/* Who answers a request Home Assistant has no command for (plan 03-04 wire values). */
export type HaBrain = 'auto' | 'claw' | 'ha' | 'off';

export type HaAgent = { id: string; name: string };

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
