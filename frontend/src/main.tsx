import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./fonts/fonts.css";
import { App } from "./shell";
import "./styles.css";

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
