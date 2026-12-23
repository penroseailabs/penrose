import { useEffect, useMemo, useState } from "react";
import { api, type UsageRequest } from "../api";

/**
 * Every model request of the chat, oldest first, while `open`; null until they are read. A chat brings only its
 * newest ones (`recent`, backend/app/api/chats.py RECENT_REQUESTS): the rest are read when a list of them opens, and
 * the new ones are added as the chat brings them.
 */
export function useAllRequests(chatId: string, recent: UsageRequest[], open: boolean): UsageRequest[] | null {
  const [read, setRead] = useState<UsageRequest[] | null>(null);
  const last = read?.at(-1)?.id ?? 0;
  // The newest ones no longer reach back to the last one read: some between them were missed.
  const behind = !read || (recent.length > 0 && recent[0].id > last);
  const newest = recent.at(-1)?.id ?? 0;
  useEffect(() => {
    if (!open || !behind) return;
    let gone = false;
    api<UsageRequest[]>(`/chats/${chatId}/requests`)
      .then((all) => !gone && setRead(all))
      .catch(() => {}); // the next request the chat brings tries again
    return () => {
      gone = true;
    };
  }, [chatId, open, behind, newest]);
  return useMemo(() => (read ? [...read, ...recent.filter((r) => r.id > last)] : null), [read, recent, last]);
}
