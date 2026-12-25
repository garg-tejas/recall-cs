import { SignIn, useAuth as useClerkAuth } from "@clerk/react";
import { useState } from "react";
import { useLocation, type Location } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import AuthLayout from "../components/auth/AuthLayout";
import { clerkAppearance } from "../components/auth/clerkAppearance";
import Button from "../components/ui/Button";
import StateMessage from "../components/ui/StateMessage";

export default function LoginPage() {
  const { isSignedIn } = useClerkAuth();
  const { status, clearSession, retrySignIn } = useAuth();
  const location = useLocation();
  // Kept from the first render: Clerk's own steps replace the history state.
  const [returnTo] = useState(() => {
    const from = (location.state as { from?: Location } | null)?.from;
    return from ? from.pathname + from.search : "/dashboard";
  });

  if (isSignedIn && status === "unauthenticated") {
    return (
      <AuthLayout mode="login" title="Almost there" subtitle="You are signed in, but your study desk did not open.">
        <StateMessage title="The server could not start your session" tone="danger">
          Check your connection and try again.
        </StateMessage>
        <Button onClick={retrySignIn}>Try again</Button>
        <Button variant="ghost" onClick={clearSession}>Use another account</Button>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      mode="login"
      title="Welcome back"
      subtitle="Sign in securely with email, Google, or GitHub."
    >
      <div className="clerk-signin-container">
        <SignIn
          routing="path"
          path="/login"
          signUpUrl="/signup"
          fallbackRedirectUrl={returnTo}
          appearance={clerkAppearance}
        />
      </div>
    </AuthLayout>
  );
}
