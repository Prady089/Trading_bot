"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";

/** Opened from a notification (#t-…): scroll to that trade once the list has loaded. */
export function useTradeLink(ready: boolean) {
  useEffect(() => {
    if (!ready) return;
    const go = () => {
      const el = location.hash.startsWith("#t-") && document.getElementById(decodeURIComponent(location.hash.slice(1)));
      if (!el) return;
      document.querySelector(".linked")?.classList.remove("linked");
      el.classList.add("linked");
      el.scrollIntoView({ block: "center" });
    };
    go();
    window.addEventListener("hashchange", go);
    return () => window.removeEventListener("hashchange", go);
  }, [ready]);
}

/** Fetch a path and re-fetch every `ms` (and whenever the app comes back to the foreground). */
export function usePoll<T>(path: string | null, ms = 15_000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pathRef = useRef(path);
  pathRef.current = path;

  const reload = useCallback(async () => {
    if (!pathRef.current) return;
    try {
      setData(await api<T>(pathRef.current));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    reload();
    if (!ms) return;
    const id = setInterval(reload, ms);
    const onVis = () => document.visibilityState === "visible" && reload();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [reload, ms, path]);

  return { data, error, reload };
}
