import { sql } from "@/lib/db";
import { getLiveWarRoom, warRoomEnabled } from "@/lib/war-room";
import { WarRoomBanner } from "./WarRoomBanner";

/**
 * Server slot under the console header (#178). Renders nothing unless
 * `MINIONS_WAR_ROOM=1` and a war room is live. A read failure (for example
 * migration 0038 not applied yet) hides the banner rather than breaking the
 * page.
 */
export async function WarRoomSlot({ tenantId }: { tenantId: string }) {
  if (!warRoomEnabled()) return null;
  try {
    const room = await getLiveWarRoom(sql(), tenantId);
    return <WarRoomBanner room={room} />;
  } catch (err) {
    console.error("war room: could not read the live war room", err);
    return null;
  }
}
