import { useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { api, forgetAnswers, ok, queryClient, sessionQuery, useAction } from "../api";
import { Button } from "../components/Button";
import { Failure } from "../components/Failure";
import { Field } from "../components/Field";
import { Heading } from "../components/Heading";

export default function SignIn() {
  const [password, setPassword] = useState("");
  const { pathname, search, hash } = useLocation();
  const navigate = useNavigate();
  const { start, busy, problem } = useAction(async () => {
    const session = await ok(api.POST("/api/v1/login", { body: { password } }));
    forgetAnswers();
    navigate({ pathname, search, hash }, { replace: true });
    queryClient.setQueryData(sessionQuery.queryKey, session);
  });

  return (
    <form
      className="form narrow"
      onSubmit={(event) => {
        event.preventDefault();
        start();
      }}
    >
      <Heading>Sign in</Heading>
      <Field
        label="Password"
        type="password"
        autoComplete="current-password"
        value={password}
        onChange={setPassword}
        focused
      />
      {problem && <Failure problem={problem} />}
      <Button primary busy={busy} waiting="Signing in…">
        Sign in
      </Button>
    </form>
  );
}
