import { useNavigate } from "react-router";
import { api, ok, queryClient, sessionQuery, useAction } from "../api";
import { Button } from "../components/Button";
import { Choice } from "../components/Choice";
import { Failure } from "../components/Failure";
import { Heading } from "../components/Heading";
import { useTheme } from "../components/theme";

export default function Settings() {
  const { theme, choose } = useTheme();
  const navigate = useNavigate();
  const signOut = useAction(async () => {
    const session = await ok(api.POST("/api/v1/logout"));
    navigate("/", { replace: true });
    queryClient.setQueryData(sessionQuery.queryKey, session);
  });

  return (
    <>
      <div className="head">
        <Heading>Settings</Heading>
      </div>
      <section className="part">
        <h2>Appearance</h2>
        <Choice
          label="Theme"
          value={theme}
          options={[
            ["device", "Same as this device"],
            ["light", "Light"],
            ["dark", "Dark"],
          ]}
          onChange={choose}
        />
      </section>
      <section className="part">
        <h2>Account</h2>
        {signOut.problem && <Failure problem={signOut.problem} />}
        <Button busy={signOut.busy} waiting="Signing out…" onClick={signOut.start}>
          Sign out
        </Button>
      </section>
    </>
  );
}
