"use client";

import Link from "next/link";
import ModelAccuracy from "@/components/ModelAccuracy";
import { useToast } from "@/components/Toast";

export default function AdvancedPage() {
  const { show, node: toast } = useToast();
  return (
    <>
      <div className="page-head">
        <div>
          <Link href="/settings" className="small">← Settings</Link>
          <h1>Advanced</h1>
          <p className="muted small">How well the forecast models are doing. You don&apos;t need this for trading.</p>
        </div>
      </div>
      <section className="card">
        <h2>Forecast accuracy</h2>
        <ModelAccuracy onMessage={show} />
      </section>
      {toast}
    </>
  );
}
