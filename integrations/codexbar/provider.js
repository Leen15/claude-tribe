// {{MARKER}}: written by `tribe install` (module codexbar); edits are overwritten.
// {{LABEL}}: plan usage of the claude-tribe account "{{ALIAS}}", served read-only by `tribe serve`.
// Set BASE_URL to http://127.0.0.1:{{PORT}} in Settings > Plugins.
defineProvider({
  id: "tribe-{{ALIAS}}",
  name: "{{LABEL}}",
  icon: { monogram: "C{{ALIAS}}", tint: "#D97757" },
  endpoints: [{ setting: "BASE_URL", policy: "https-or-loopback-http" }],
  settings: [
    {
      key: "BASE_URL",
      title: "Service URL",
      subtitle: "Local usage service, e.g. http://127.0.0.1:{{PORT}}",
      type: "plain",
    },
  ],
  async fetchUsage(ctx) {
    const base = String(ctx.settings.get("BASE_URL") || "http://127.0.0.1:{{PORT}}").replace(/\/+$/, "");
    const response = await ctx.http.getJSON(base + "/usage?account={{ALIAS}}");
    const d = response.json;
    if (!d || typeof d !== "object") throw ctx.fail.parseFailure("Unexpected response from usage service");

    const win = (w, minutes) =>
      w && typeof w.usedPercent === "number"
        ? { usedPercent: w.usedPercent, resetsAt: w.resetsAt || undefined, windowMinutes: minutes }
        : undefined;
    const primary = win(d.fiveHour, 300);
    const secondary = win(d.sevenDay, 10080);

    if (!primary && !secondary) {
      switch (d.status) {
        case "token_expired":
          throw ctx.fail.authenticationExpired("{{LABEL}} token expired: use Claude Code on this account to renew it");
        case "no_credentials":
          throw ctx.fail.missingCredential("No credentials found for the {{ALIAS}} profile");
        default:
          throw ctx.fail.providerUnavailable("Usage unavailable (" + (d.lastError || d.status || "unknown") + ")");
      }
    }

    const snapshot = { primary, secondary, dataConfidence: d.status === "ok" ? "exact" : "estimated" };
    if (d.status !== "ok") {
      snapshot.details = [{
        title: "Status",
        rows: [{ label: "Data", value: "Stale (" + d.status + ")", secondaryValue: "Age " + Math.round((d.ageSeconds || 0) / 60) + " min" }],
      }];
    }
    return snapshot;
  },
});
