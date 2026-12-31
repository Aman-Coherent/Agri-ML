import { Suspense } from "react";

import { SignInForm } from "@/components/auth/SignInForm";

export default function SignInPage() {
  return (
    <Suspense>
      <SignInForm google={!!process.env.AUTH_GOOGLE_ID} github={!!process.env.AUTH_GITHUB_ID} />
    </Suspense>
  );
}
