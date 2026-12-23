/**
 * The conversations kept on this phone, to read while it cannot reach the computer: the chat list and each chat as the
 * computer last gave it. Every time the link comes up, the list is read and each chat that changed since it was kept is
 * read again, newest first, one at a time in the background; what the app reads while linked is kept as it arrives.
 * Without the link, the app's reads of these are answered from here at once instead of waiting for the computer.
 * Kept in the app's Cache Storage (asked to persist), which stays until the user clears the app's data.
 */

import type { Tunnel } from "./tunnel";

const CACHE = "relay-offline";
const LIST = "/api/chats";
/** When each chat was last changed, as kept: a chat whose stamp matches the list's is not read again. */
const STAMPS = "/offline/stamps";
/** The reads kept here: the chat list and one chat (not its sub-paths, which change what the app does). */
const KEPT = /^\/api\/chats(\/[0-9a-f]+)?$/;

type Chat = { id: string; updated?: number };

export const keeps = (url: string) => KEPT.test(url);

async function open(): Promise<Cache | null> {
  if (!("caches" in window)) return null;
  return caches.open(CACHE);
}

/** A kept answer, marked so it can be told apart; null when there is none. */
export async function kept(url: string): Promise<Response | null> {
  const found = await (await open())?.match(url);
  if (!found) return null;
  return new Response(await found.text(), { status: 200, headers: { "Content-Type": "application/json", "X-Offline": "1" } });
}

/** Keep an answer the computer gave (a 200's JSON text). */
export async function keep(url: string, json: string) {
  await (await open())?.put(url, new Response(json, { headers: { "Content-Type": "application/json" } }));
}

async function stamps(cache: Cache): Promise<Record<string, number>> {
  const found = await cache.match(STAMPS);
  return found ? ((await found.json()) as Record<string, number>) : {};
}

let syncing = false;

/** Bring the kept chats up to date with the computer: the list, then each changed chat; deleted chats are dropped.
 *  Stops quietly when the link drops (the next link-up carries on). */
export async function sync(tunnel: Tunnel) {
  if (syncing) return;
  syncing = true;
  try {
    const cache = await open();
    if (!cache) return;
    void navigator.storage?.persist?.().catch(() => false);
    const list = await tunnel.request("GET", "/chats");
    if (list.status !== 200 || !Array.isArray(list.body)) return;
    const chats = list.body as Chat[];
    await keep(LIST, JSON.stringify(chats));
    const held = await stamps(cache);
    const ids = new Set(chats.map((c) => c.id));
    for (const id of Object.keys(held))
      if (!ids.has(id)) {
        delete held[id];
        await cache.delete(`/api/chats/${id}`);
      }
    // Newest first (the list comes sorted so), so the chats most likely to be opened are ready soonest.
    for (const chat of chats) {
      if (tunnel.state !== "linked") break;
      const stamp = chat.updated ?? 0;
      if (held[chat.id] === stamp && (await cache.match(`/api/chats/${chat.id}`))) continue;
      // One chat that cannot be read now does not hold up the others; it is tried again at the next link-up.
      const detail = await tunnel.request("GET", `/chats/${chat.id}`).catch(() => null);
      if (detail?.status !== 200) continue;
      await keep(`/api/chats/${chat.id}`, typeof detail.body === "string" ? detail.body : JSON.stringify(detail.body));
      held[chat.id] = stamp;
      await cache.put(STAMPS, new Response(JSON.stringify(held)));
    }
  } catch {
    // The link dropped mid-way, or storage is full: what was kept stays, and the next link-up tries again.
  } finally {
    syncing = false;
  }
}
