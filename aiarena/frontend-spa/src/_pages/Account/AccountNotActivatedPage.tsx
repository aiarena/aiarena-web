import { Link } from "react-router";
import { reverseUrl } from "@/_lib/reverseUrl";
import AccountCard from "./_components/AccountCard";
import ResendActivationForm from "./_components/ResendActivationForm";

/** Where signing in lands when the password is right but the account was
 * never activated. */
export default function AccountNotActivatedPage() {
  return (
    <AccountCard
      title="Your account isn't activated yet"
      intro={
        <>
          Open the activation link we emailed you when you registered, then log
          in. Can't find it? Enter the email you registered with and we'll
          send a new one.
        </>
      }
      footer={<Link to={reverseUrl("login")}>Back to log in</Link>}
    >
      <ResendActivationForm />
    </AccountCard>
  );
}
