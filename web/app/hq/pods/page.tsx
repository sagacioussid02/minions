import { redirect } from "next/navigation";

// Project pods live on Home's floor (#235); /hq/pods used to 404.
export default function PodsPage() {
  redirect("/hq#pods");
}
