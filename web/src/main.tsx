import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

function App() {
  return <main>wsim console</main>
}

const root = document.getElementById("root")
if (root === null) {
  throw new Error("the page has no root element")
}
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
