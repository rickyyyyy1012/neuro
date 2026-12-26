import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "./styles/base.css"; // before the pages, so that a page's own rules win
import "./styles/shell.css";
import App from "./App";
import { ServiceProvider } from "./lib/service";
import { Splash } from "./lib/splash";
import { ToastProvider } from "./lib/toast";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ToastProvider>
      <ServiceProvider>
        <App />
        <Splash />
      </ServiceProvider>
    </ToastProvider>
  </StrictMode>,
);
