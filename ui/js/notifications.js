import { store } from "./store.js";

let audio;

export async function unlockAudio() {
  try {
    const Audio = globalThis.AudioContext || globalThis.webkitAudioContext;
    if (!Audio) return;
    audio ??= new Audio();
    if (audio.state === "suspended") await audio.resume();
  } catch {
    audio = null;
  }
}

export async function requestBrowserPermission() {
  try {
    return await globalThis.Notification?.requestPermission();
  } catch {
    return "denied";
  }
}

function browserNotify(title, body) {
  if (store.server?.settings?.browser_notify_enabled !== true || globalThis.Notification?.permission !== "granted") return false;
  try {
    new Notification(title, { body, silent: true });
    return true;
  } catch {
    return false;
  }
}

function playTone() {
  if (store.server?.settings?.sound_enabled !== true || audio?.state !== "running") return false;
  try {
    const tone = audio.createOscillator();
    const gain = audio.createGain();
    const start = audio.currentTime;
    tone.type = "sine";
    tone.frequency.value = 660;
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(0.055, start + 0.025);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.17);
    tone.connect(gain);
    gain.connect(audio.destination);
    tone.start(start);
    tone.stop(start + 0.18);
    return true;
  } catch {
    return false;
  }
}

export function announce(title, body = "") {
  return { browser: browserNotify(title, body), sound: playTone() };
}
