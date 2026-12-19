import { redirect } from "next/navigation";

// The activity feed lives on Home (#235, #242); /hq/activity used to 404.
export default function ActivityPage() {
  redirect("/hq");
}
