// Pico Pad - drives ~/pico/host/herdr_pad.py from inside Herdr.
// Shows the 4x4 LED layout and agent slots using the Codex Micro legend,
// and lets you press pad keys / switch layers / adjust brightness.

import { View, div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, theme, window, run, nextCommand, props, closeOverlay } from "herdr";

const API = "http://127.0.0.1:7317";

const STATE_LABEL = {
  idle: "Idle",
  working: "Thinking",
  blocked: "Requires input",
  done: "Complete",
  error: "Error",
  empty: "No agent",
};

function rgb(color) {
  const [r, g, b] = Array.isArray(color) ? color : [0, 0, 0];
  const hex = (n) => Math.max(0, Math.min(255, Math.round(Number(n) || 0))).toString(16).padStart(2, "0");
  return `#${hex(r)}${hex(g)}${hex(b)}`;
}

function inkFor(color) {
  const [r = 0, g = 0, b = 0] = Array.isArray(color) ? color : [];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 150 ? "#101216" : "#ffffff";
}

export default class PicoPad extends View {
  init(_props, cx) {
    this.status = null;
    this.error = null;
    this.loading = false;
    this.wasVisible = false;
    this.overlay = props()?.overlay ?? null;
    if (checking()) return;

    cx.timer.every(1000, (cx) => {
      const visible = window()?.visible !== false;
      if (!visible) {
        this.wasVisible = false;
        return;
      }
      if (!this.wasVisible) {
        this.wasVisible = true;
        this.refresh(cx);
      } else {
        this.refresh(cx);
      }
    });

    cx.spawn(async (cx) => {
      await this.refresh(cx);
      for (;;) {
        const raw = await nextCommand();
        const name = String(raw).split(".").pop();
        if (name === "layer1") await this.post("/layer", { layer: 1 }, cx);
        else if (name === "layer2") await this.post("/layer", { layer: 2 }, cx);
        else if (name === "toggle_layer" || name === "toggle" || name === "layer") {
          const layer = this.status?.layer === 2 ? 1 : 2;
          await this.post("/layer", { layer }, cx);
        } else if (name === "refresh") {
          await this.refresh(cx);
        }
      }
    });
  }

  async refresh(cx) {
    if (this.loading) return;
    this.loading = true;
    try {
      const res = await fetch(`${API}/status`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      this.status = await res.json();
      this.error = null;
    } catch (e) {
      this.error = String(e?.message ?? e);
      this.status = null;
    } finally {
      this.loading = false;
      cx.notify();
    }
  }

  async post(path, body, cx) {
    try {
      const res = await fetch(`${API}${path}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.error ?? `HTTP ${res.status}`);
      if (data && data.keys) this.status = data;
      this.error = null;
    } catch (e) {
      this.error = String(e?.message ?? e);
    }
    cx?.notify();
  }

  layerButton(t, label, value) {
    const active = this.status?.layer === value;
    return h_flex().id(`pico-layer-${value}`).flex_1().items_center().justify_center().h(28).rounded(6)
      .bg(active ? t.accent : t.raised).text_color(active ? t.accent_foreground : t.muted)
      .text_size(11).font_semibold().cursor_pointer().hover((s) => s.opacity(0.88))
      .on_click((_e, cx) => this.post("/layer", { layer: value }, cx))
      .child(label);
  }

  stepButton(t, id, label, delta) {
    return h_flex().id(id).items_center().justify_center().h(24).px(8).rounded(5)
      .bg(t.raised).text_color(t.foreground).text_size(12).cursor_pointer()
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => {
        const current = Number(this.status?.brightness ?? 0.6);
        this.post("/brightness", { value: Math.max(0.05, Math.min(1, current + delta)) }, cx);
      })
      .child(label);
  }

  render(_cx) {
    const t = theme();
    const s = this.status;
    const connected = Boolean(s?.connected);
    const keys = s?.keys ?? {};
    const layer = Number(s?.layer ?? 1);

    const header = h_flex().items_center().gap(8)
      .child(div().size(8).rounded(4).bg(connected ? t.done : t.blocked))
      .child(div().flex_1().font_semibold().text_size(13).child("Pico Pad"))
      .child(div().text_size(11).text_color(connected ? t.muted : t.blocked)
        .child(connected ? `Layer ${layer}` : "Offline"))
      .when(Boolean(this.overlay), (el) => el.child(
        div().id("pico-close").size(20).rounded(5).flex().items_center().justify_center()
          .text_size(13).text_color(t.muted).cursor_pointer().hover((st) => st.bg(t.hover))
          .on_click(() => closeOverlay(this.overlay)).child("×")));

    if (!s) {
      return v_flex().size_full().bg(t.surface).p(12).gap(8).text_color(t.foreground)
        .child(header)
        .child(v_flex().flex_1().items_center().justify_center().gap(6)
          .child(div().text_size(12).text_color(t.muted).child("Pad daemon offline"))
          .child(div().text_size(10.5).text_color(t.dim).child("systemctl --user start herdr-pad"))
          .when(Boolean(this.error), (el) => el.child(
            div().text_size(10.5).text_color(t.blocked).child(this.error))));
    }

    const rows = [];
    for (let r = 0; r < 4; r++) {
      const row = h_flex().gap(4).w_full();
      for (let c = 0; c < 4; c++) {
        const v = r * 4 + c;
        const k = keys[String(v)] ?? { label: "?", color: [0, 0, 0], hint: "" };
        const state = k.state && k.state !== "empty" ? (STATE_LABEL[k.state] ?? k.state) : "";
        row.child(
          v_flex().id(`pico-key-${v}`).flex_1().h(46).rounded(6).border_1().border_color(t.border)
            .bg(rgb(k.color)).items_center().justify_center().gap(1).cursor_pointer()
            .tooltip(k.hint || k.label).hover((st) => st.opacity(0.85))
            .on_click((_e, cx) => this.post("/press", { key: v }, cx))
            .child(div().text_size(10.5).font_semibold().text_color(inkFor(k.color)).child(k.label))
            .when(Boolean(state), (el) => el.child(
              div().text_size(8).text_color(inkFor(k.color)).child(state)))
        );
      }
      rows.push(row);
    }

    const agentKeys = Object.entries(keys)
      .filter(([, k]) => k.kind === "agent")
      .sort((a, b) => Number(a[0]) - Number(b[0]));

    const agentRows = agentKeys.map(([v, k]) => {
      const empty = k.state === "empty";
      return h_flex().id(`pico-agent-${v}`).items_center().gap(6).h(24).px(6).rounded(5)
        .when(!empty, (el) => el.cursor_pointer().hover((st) => st.bg(t.hover))
          .on_click(() => run("agent.select", { index: Number(v) + 1 })))
        .child(div().size(8).rounded(4).flex_none().bg(rgb(k.color)).border_1().border_color(t.border))
        .child(div().w(22).flex_none().text_size(10.5).text_color(t.dim).child(k.label))
        .child(div().flex_1().min_w(0).truncate().text_size(11).text_color(empty ? t.dim : t.foreground)
          .child(empty ? "No agent" : (k.agent || "agent")))
        .child(div().flex_none().text_size(10).text_color(empty ? t.dim : t.muted)
          .child(STATE_LABEL[k.state] ?? k.state ?? ""));
    });

    const legendRow = h_flex().gap(5).items_center().text_size(9.5).text_color(t.dim)
      .child(div().size(6).rounded(3).bg("#ffffff").border_1().border_color(t.border)).child("Idle")
      .child(div().size(6).rounded(3).bg("#0078ff")).child("Think")
      .child(div().size(6).rounded(3).bg("#00dc50")).child("Done")
      .child(div().size(6).rounded(3).bg("#ffaa00")).child("Input")
      .child(div().size(6).rounded(3).bg("#ff2d2d")).child("Error");

    const brightness = Number(s.brightness ?? 0.6);

    return v_flex().size_full().bg(t.surface).p(12).gap(8).text_color(t.foreground)
      .child(header)
      .child(h_flex().gap(6).w_full()
        .child(this.layerButton(t, "Home", 1))
        .child(this.layerButton(t, "Dev", 2)))
      .child(v_flex().gap(4).w_full().children(rows))
      .child(legendRow)
      .child(v_flex().gap(1).w_full()
        .child(div().text_size(10).font_semibold().text_color(t.muted).child("AGENT KEYS"))
        .children(agentRows))
      .child(div().flex_1())
      .child(h_flex().items_center().gap(6).w_full()
        .child(div().flex_1().text_size(10.5).text_color(t.dim)
          .child(`Brightness ${Math.round(brightness * 100)}%`))
        .child(this.stepButton(t, "pico-dim", "−", -0.1))
        .child(this.stepButton(t, "pico-bright", "+", 0.1)))
      .when(Boolean(this.error), (el) => el.child(
        div().text_size(10).text_color(t.blocked).child(this.error)))
      .child(div().text_size(9.5).text_color(t.dim)
        .child(this.overlay
          ? "Click a key to press it · Pad key 16 switches layer · Esc closes"
          : "Click a key to press it · Pad key 16 switches layer"));
  }
}
