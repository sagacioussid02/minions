import { redirect } from "next/navigation";

// There is no per-project page yet (#235); a project's work lives on the
// Sprint board, which filters by project. /hq/projects/<slug> used to 404.
export default function ProjectPage() {
  redirect("/hq/sprint");
}
