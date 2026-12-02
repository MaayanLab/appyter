<script>
  import DOMPurify from 'dompurify'
  import markdown_it from '@/lib/markdown_it'

  export let data
  let rendered

  // like jupyter, html in markdown is sanitized (markdown may contain values from users)
  $: rendered = DOMPurify.sanitize(markdown_it.render(data))
</script>

{@html rendered}
