import { redirect } from "next/navigation";

// There is no public home page. `src/proxy.ts` sends signed-out visitors to /login before
// this renders, so only signed-in agents get here.
export default function Home() {
  redirect("/tickets");
}
