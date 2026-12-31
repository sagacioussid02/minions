import { SignUp } from "@clerk/nextjs";

// New users go straight to the onboarding wizard. (They would previously
// land on /hq and rely on the HQ layout gate to bounce them to /onboard;
// going direct removes the extra hop and the confusing flash of HQ.)
export default function SignUpPage() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] p-6">
      <SignUp fallbackRedirectUrl="/onboard" />
    </div>
  );
}
