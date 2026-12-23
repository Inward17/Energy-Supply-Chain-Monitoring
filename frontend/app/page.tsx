import { Landing } from "@/components/landing/landing"

/** The dashboard lived at "/" until Dec 2026, so links like /#map are out
 *  there. Send them on before first paint. */
const OLD_LINKS = `(function(){function go(){var h=location.hash;
if(location.pathname==='/'&&/^#(overview|map|risk|market|reroute|spr|war|history)$/.test(h))location.replace('/dashboard/'+h)}
go();addEventListener('hashchange',go)})()`

export default function Page() {
  return (
    <>
      <script dangerouslySetInnerHTML={{ __html: OLD_LINKS }} />
      <Landing />
    </>
  )
}
