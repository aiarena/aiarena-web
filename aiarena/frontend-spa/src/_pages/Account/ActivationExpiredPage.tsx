import { Link } from "react-router";
import { socialLinks } from "@/_data/socialLinks";
import { reverseUrl } from "@/_lib/reverseUrl";
import AccountCard from "./_components/AccountCard";

/** Where signing in lands when the password is right but the account's
 * activation window has passed. Activation links can't be resent then, so an
 * admin activates it instead. */
export default function ActivationExpiredPage() {
  return (
    <AccountCard
      title="Your activation link has expired"
      footer={<Link to={reverseUrl("login")}>Back to log in</Link>}
    >
      <p className="text-sm text-gray-300">
        Your account was never activated, and it's now too late to send a new
        activation link. Ask an admin on our{" "}
        <a href={socialLinks.discord} target="_blank" rel="noreferrer">
          Discord
        </a>{" "}
        to activate it for you.
      </p>
    </AccountCard>
  );
}
