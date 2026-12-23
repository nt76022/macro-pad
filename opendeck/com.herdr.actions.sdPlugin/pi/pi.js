// Shared helpers for the Herdr Controls property inspectors.

function colorValue(value, fallback) {
  const match = /^#?([0-9a-f]{6})$/i.exec(String(value || "").trim());
  return match ? "#" + match[1].toLowerCase() : fallback;
}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    const out = {};
    for (const key of Object.keys(value).sort()) out[key] = canonical(value[key]);
    return out;
  }
  return value;
}

function sameJson(a, b) {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}

function openPI(port, uuid, registerEvent, rawActionInfo, onReady) {
  const actionInfo = JSON.parse(rawActionInfo);
  let settings = (actionInfo.payload && actionInfo.payload.settings) || {};
  const ws = new WebSocket("ws://127.0.0.1:" + port);
  const pending = [];
  let isOpen = false;

  const push = (partial) => {
    settings = Object.assign({}, settings, partial);
    const message = JSON.stringify({
      event: "setSettings",
      context: actionInfo.context,
      payload: settings,
    });
    if (isOpen) ws.send(message);
    else pending.push(message);
  };

  ws.onopen = () => {
    ws.send(JSON.stringify({ event: registerEvent, uuid: uuid }));
    isOpen = true;
    for (const message of pending.splice(0)) ws.send(message);
    document.body.classList.remove("disconnected");
    onReady(actionInfo, settings, push);
  };

  ws.onclose = () => {
    isOpen = false;
    document.body.classList.add("disconnected");
  };

  ws.onerror = () => {
    document.body.classList.add("disconnected");
  };

  ws.onmessage = (event) => {
    try {
      const message = JSON.parse(event.data);
      if (message.event === "didReceiveSettings" && message.payload && message.payload.settings) {
        settings = message.payload.settings;
      }
    } catch (_) {
      // Ignore non-JSON messages.
    }
  };

  return { push, actionInfo };
}
