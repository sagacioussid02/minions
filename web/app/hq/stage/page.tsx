import { redirect } from "next/navigation";

// Stage transcripts are meeting transcripts (#235); the stage index itself
// has no page, and the transcript breadcrumb links here. /hq/stage used to 404.
export default function StagePage() {
  redirect("/hq/meetings");
}
