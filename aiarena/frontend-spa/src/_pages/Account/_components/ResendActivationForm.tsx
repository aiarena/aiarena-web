import { useState } from "react";
import { graphql, useMutation } from "react-relay";
import Form from "@/_components/_actions/Form";
import { socialLinks } from "@/_data/socialLinks";
import useBackendErrors from "@/_lib/useBackendErrors";
import AccountInput from "./AccountInput";
import { EmailDelayNote, FormAlert, FormSuccess } from "./FormMessages";
import { splitAccountErrors } from "./splitAccountErrors";
import { ResendActivationFormMutation } from "./__generated__/ResendActivationFormMutation.graphql";

/** Asks for the registered email and sends a fresh activation link to it. */
export default function ResendActivationForm() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);

  const [resend, resending] = useMutation<ResendActivationFormMutation>(graphql`
    mutation ResendActivationFormMutation($input: ResendActivationEmailInput!) {
      resendActivationEmail(input: $input) {
        errors {
          field
          messages
        }
      }
    }
  `);
  const { backendErrors, onCompleted, onError } = useBackendErrors(
    "resendActivationEmail",
  );
  const { byField, general } = splitAccountErrors(backendErrors, ["email"]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    resend({
      variables: { input: { email } },
      onCompleted: (...args) => setSent(onCompleted(...args)),
      onError,
    });
  };

  if (sent) {
    // Deliberately the same message whether or not the address has a pending
    // account, so this form can't be used to probe for accounts.
    return (
      <FormSuccess>
        If <strong>{email}</strong> belongs to an account that isn't activated
        yet, a new activation link is on its way.
        <EmailDelayNote />
        <p className="mt-2 text-gray-300">
          Links can't be resent once an account's activation has expired. If
          nothing arrives, ask an admin on our{" "}
          <a href={socialLinks.discord} target="_blank" rel="noreferrer">
            Discord
          </a>
          .
        </p>
      </FormSuccess>
    );
  }

  return (
    <>
      <FormAlert messages={general} />
      <Form
        handleSubmit={handleSubmit}
        loading={resending}
        submitTitle="Send activation email"
      >
        <AccountInput
          id="email"
          label="Email"
          type="email"
          value={email}
          onChange={setEmail}
          autoComplete="email"
          autoFocus
          errors={byField.email}
        />
      </Form>
    </>
  );
}
