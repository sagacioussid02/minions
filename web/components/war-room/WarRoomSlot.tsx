import { sql } from "@/lib/db";
import { getLiveWarRoom, warRoomCounts } from "@/lib/war-room";
import { WarRoomBanner } from "./WarRoomBanner";

/**
 * Server slot under the console header (#178). Renders nothing unless a
 * war room is live. A read failure (for example
 * migration 0038 not applied yet) hides the banner rather than breaking the
 * page.
 */
export async function WarRoomSlot({ tenantId }: { tenantId: string }) {
  try {
    const db = sql();
    const room = await getLiveWarRoom(db, tenantId);
    if (!room) return null;
    // #178 chunk 2: open P0/P1 work planned under this war room.
    const counts = await warRoomCounts(db, tenantId, room.id).catch(() => null);
    return <WarRoomBanner room={room} counts={counts} />;
  } catch (err) {
    console.error("war room: could not read the live war room", err);
    return null;
  }
}
