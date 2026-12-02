// useSerialSave——面板字段级保存的串行队列（c-agent-visible-page-fill）。
// 同一面板的自动保存/手动保存共用一个队列：后一次等前一次完成，避免旧请求
// 返回覆盖新值；失败只影响本次 Promise，不阻塞后续。

import { useCallback, useRef } from "react";

export function useSerialSave<TArgs extends unknown[]>(
  fn: (...args: TArgs) => Promise<void>,
) {
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const chainRef = useRef<Promise<unknown>>(Promise.resolve());
  return useCallback((...args: TArgs): Promise<void> => {
    const run = chainRef.current.then(() => fnRef.current(...args));
    chainRef.current = run.catch(() => undefined);
    return run;
  }, []);
}
