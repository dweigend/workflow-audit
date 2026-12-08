<script lang="ts">
  import { statusMark, type Status } from "#lib/graph/node-meta.ts";

  let { status, text }: { status: Status; text: string } = $props();
</script>

<span
  class="num inline-flex items-center gap-1 border px-1 text-[10.5px] leading-4 uppercase"
  class:border-ok={status === "ok"}
  class:text-ok={status === "ok"}
  class:border-warn={status === "warn"}
  class:text-warn={status === "warn"}
  class:border-crit={status === "crit"}
  class:text-crit={status === "crit"}
  class:border-line={status === "neutral"}
  class:text-text-2={status === "neutral"}
>
  <span aria-hidden="true">{statusMark[status]}</span>{text}
</span>
