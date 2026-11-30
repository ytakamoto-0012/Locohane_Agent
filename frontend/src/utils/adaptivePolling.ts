import { useEffect } from 'react';

// 他のセッションが生成中かどうかを知るライブpushの仕組みが無いため、ポーリングで代替している
// （app.py の _generating_thread_ids、/locohane/threads・/locohane/threads/{id}/status・/locohane/threads/generating）。
// 開いているタブごとに問い合わせるため、利用者が多いと件数がそのままサーバーの負荷になる。そこで間隔を状況で変える。
//
// - 何も生成中でない間は POLL_IDLE_MS（他で生成が始まったと気づくのが少し遅れるだけ。並列送信の拒否は
//   サーバーの on_message が最終的に行う）。
// - 生成中を見つけたら POLL_FAST_MS から始め、生成中が続くほど延ばして POLL_ACTIVE_MAX_MS で止める。
//   承認待ち・質問待ち・3D ビューアの待機のように、生成中のまま長く待つことがあるため（ずっと短い間隔で
//   問い合わせ続けない）。
// - タブが見えていない間は問い合わせない。見えるようになったらすぐ1回問い合わせる（戻ったタブの表示はすぐ最新になる）。
export const POLL_FAST_MS = 3000;
export const POLL_ACTIVE_MAX_MS = 15000;
export const POLL_IDLE_MS = 20000;
// 生成中が続いた時間 1 秒につき延ばす間隔（ミリ秒）。1 分で 9 秒、2 分で上限の 15 秒。
const POLL_BACKOFF_PER_SECOND_MS = 100;

/** 次に問い合わせるまでの待ち時間。activeForMs は生成中が続いている時間（生成中でなければ null）。 */
export function nextPollDelay(activeForMs: number | null): number {
  if (activeForMs === null) return POLL_IDLE_MS;
  const delay = POLL_FAST_MS + Math.floor(activeForMs / 1000) * POLL_BACKOFF_PER_SECOND_MS;
  return Math.min(delay, POLL_ACTIVE_MAX_MS);
}

/**
 * poll を、上の間隔で繰り返し呼ぶ。poll は「生成中のものがあったか」を返す（失敗は false 扱い）。
 * isStale() が true になったら、その poll の結果を画面へ反映しないこと（スレッドが変わった・閉じた後に届いた応答）。
 * poll が変わる（依存する値が変わる）と最初からやり直す。enabled が false の間は何もしない。
 */
export function useAdaptivePolling(poll: (isStale: () => boolean) => Promise<boolean>, enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let activeSince: number | null = null;
    const isStale = () => stopped;

    const schedule = (delay: number) => {
      if (timer !== undefined) clearTimeout(timer);
      timer = setTimeout(run, delay);
    };
    const run = async () => {
      timer = undefined;
      // 見えていないタブでは問い合わせない（次は visibilitychange で再開する）。
      if (stopped || inFlight || document.hidden) return;
      inFlight = true;
      let active = false;
      try {
        active = await poll(isStale);
      } catch {
        active = false;
      } finally {
        inFlight = false;
      }
      if (stopped) return;
      const now = Date.now();
      if (!active) activeSince = null;
      else if (activeSince === null) activeSince = now;
      schedule(nextPollDelay(activeSince === null ? null : now - activeSince));
    };
    const onVisibilityChange = () => {
      if (!document.hidden && !inFlight) schedule(0);
    };

    document.addEventListener('visibilitychange', onVisibilityChange);
    void run();
    return () => {
      stopped = true;
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [poll, enabled]);
}
