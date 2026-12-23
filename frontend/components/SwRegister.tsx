"use client";

import { useEffect } from "react";
import { pushRefresh } from "@/lib/push";

export default function SwRegister() {
  useEffect(() => {
    if ("serviceWorker" in navigator && process.env.NODE_ENV === "production") {
      navigator.serviceWorker.register("/sw.js").then(() => pushRefresh()).catch(() => {});
    }
  }, []);
  return null;
}
