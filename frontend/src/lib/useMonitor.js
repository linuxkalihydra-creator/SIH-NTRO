import { useEffect, useRef, useState } from 'react';
import { getMonitor, getMonitorAlerts } from '../api/client.js';

const POLL_MS = 2000;
const RUNNING = ['starting', 'running'];

export const isRunning = (status) => RUNNING.includes(status?.state);

/**
 * Follows the monitoring of a live dataset: its status every two seconds while it runs, and
 * the alerts whenever something new has been analysed. `onChange(status)` is called when the
 * analysis on the server has moved on since the last look, so the page can load it, and
 * `onEnd(status)` when monitoring ends while we are watching.
 *
 * Returns null until the first answer, then {id, status, alerts, at, error}, or {missing: true} if the server
 * has no record of the monitoring.
 */
export default function useMonitor(datasetId, { onChange, onEnd } = {}, nonce = 0) {
  const [state, setState] = useState(null);
  const handlers = useRef({ onChange, onEnd });
  useEffect(() => { handlers.current = { onChange, onEnd }; });

  useEffect(() => {
    if (!datasetId) return undefined;
    const controller = new AbortController();
    let timer = 0;
    let revision = null;
    let wasRunning = false;
    const tick = async () => {
      let wait = POLL_MS;
      try {
        const status = await getMonitor(datasetId, controller.signal);
        const changed = status.revision !== revision;
        const alerts = changed ? await getMonitorAlerts(datasetId, {}, controller.signal) : null;
        if (controller.signal.aborted) return;
        setState((current) => ({ id: datasetId, status, alerts: alerts ?? current?.alerts ?? [], at: Date.now(), error: null }));
        if (changed && status.ready) handlers.current.onChange?.(status, revision === null);
        revision = status.revision;
        if (!isRunning(status)) {
          if (wasRunning) handlers.current.onEnd?.(status);
          return; // nothing will change any more
        }
        wasRunning = true;
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error?.response?.status === 404) { // never monitored, or its record was removed
          setState({ id: datasetId, status: null, alerts: [], at: Date.now(), error: null, missing: true });
          return;
        }
        wait = POLL_MS * 3;
        setState((current) => (current?.id === datasetId ? { ...current, error } : { id: datasetId, status: null, alerts: [], at: Date.now(), error }));
      }
      timer = setTimeout(tick, wait);
    };
    tick();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [datasetId, nonce]);

  return datasetId && state?.id === datasetId ? state : null;
}
