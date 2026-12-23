import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import App from "./App";
import { ServiceProvider } from "./lib/service";
import { ToastProvider } from "./lib/toast";
import "./styles/base.css";
import "./styles/shell.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ToastProvider>
      <ServiceProvider>
        <App />
      </ServiceProvider>
    </ToastProvider>
  </StrictMode>,
);
