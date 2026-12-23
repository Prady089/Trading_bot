import type { ModelStats } from "@/lib/api";
import { num } from "@/lib/format";

/** Honest summary of how the forecast model did on recent index candles it never saw. */
export default function ModelNote({ m }: { m: ModelStats }) {
  return (
    <details className="model-note">
      <summary>
        <span>Model check: <strong>{m.direction_accuracy_pct?.toFixed(0) ?? "–"}%</strong> right on index direction (50% = coin flip)</span>
      </summary>
      <p className="small muted">
        Active model: <strong>{m.model}</strong>. It learns from NIFTY 50 stock candles (never traded) and forecasts each index
        {" "}{m.horizon_minutes} minutes ahead. Tested on the latest {m.test_rows.toLocaleString("en-IN")} index candles, each window
        predicted by a model trained only on earlier data:
      </p>
      <ul className="small">
        <li>
          Direction right: {num(m.direction_accuracy_pct, 1)}%
          {m.always_up_pct != null && <> (always guessing &quot;up&quot; scored {m.always_up_pct.toFixed(1)}%)</>}
        </li>
        {m.fold_ic && m.fold_ic.length > 0 && (
          <li>Skill (IC) in each test window: {m.fold_ic.map((x) => x?.toFixed(2) ?? "–").join(", ")}. Only consistently above 0 means real skill.</li>
        )}
        <li>Average move captured by following it: {num(m.follow_return_pct, 3)}% per hour, before costs</li>
        <li>Average forecast size: {num(m.avg_forecast_pct, 3)}%. A futures round trip costs about 0.12%.</li>
      </ul>
      <p className="small muted">Treat forecasts as weak hints. &quot;If forecast is right&quot; profits assume the full predicted move happens.</p>
    </details>
  );
}
