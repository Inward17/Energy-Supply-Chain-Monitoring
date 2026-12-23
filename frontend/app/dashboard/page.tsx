import type { Metadata } from "next"
import { App } from "@/components/m/shell"

export const metadata: Metadata = { title: "Dashboard · MERIDIAN" }

export default function Page() {
  return <App />
}
