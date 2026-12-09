import { redirect } from "next/navigation";

// The job list lives on the Crew page (#242); /hq/jobs used to 404.
export default function JobsPage() {
  redirect("/hq/crew#jobs");
}
