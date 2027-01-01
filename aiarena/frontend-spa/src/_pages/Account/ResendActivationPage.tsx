import { Link } from "react-router";
import { reverseUrl } from "@/_lib/reverseUrl";
import AccountCard from "./_components/AccountCard";
import ResendActivationForm from "./_components/ResendActivationForm";

export default function ResendActivationPage() {
  return (
    <AccountCard
      title="Resend activation email"
      intro="Enter the email you registered with and we'll send a fresh activation link."
      footer={<Link to={reverseUrl("login")}>Back to log in</Link>}
    >
      <ResendActivationForm />
    </AccountCard>
  );
}
