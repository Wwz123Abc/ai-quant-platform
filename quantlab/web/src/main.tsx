import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { adoptTokenFromUrl, ApiError, BASE } from "./api/client";
import App from "./App";
import "./styles.css";

adoptTokenFromUrl();

// Under the ledger site the whole site shares one navigation bar (the ledger's sitenav.js); on its own, this app keeps its sidebar.
// ?embed=1: the page is shown inside the ledger's home page (as a frame), without the top bar and the title, and tells its height to the parent
const EMBED = new URLSearchParams(location.search).get("embed") === "1";
if (EMBED) {
  document.documentElement.dataset.embed = "1";
  const tell = () => window.parent.postMessage({ quantlabHeight: document.body.offsetHeight }, location.origin);
  new ResizeObserver(tell).observe(document.body);
  window.addEventListener("load", tell);
}
if (BASE) {
  document.documentElement.dataset.theme = "dark";   // the site look: black page, frosted panels (see the end of styles.css)
}
if (BASE && !EMBED) {
  const nav = document.createElement("script");
  nav.src = "/assets/sitenav.js?v=" + Math.floor(Date.now() / 3600000);   // a new URL each hour, so a stale copy is never kept
  nav.defer = true;
  document.head.appendChild(nav);
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      refetchOnWindowFocus: false,
      // Retry only failures that might be temporary: network errors and 5xx, never 4xx.
      retry: (count, err) => count < 2 && (!(err instanceof ApiError) || err.status === 0 || err.status >= 500),
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>{/* the pages are at /rules and /analyze; only the assets and the API live under the base path */}
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
