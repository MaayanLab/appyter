<script>
  /*
   * The (?) help icon shown next to field labels, kept consistent with the
   *  jinja2-rendered fields: `<sup data-toggle="tooltip" title="...">`.
   * Profiles with bootstrap turn these into bootstrap tooltips by delegation
   *  (so it also works for elements rendered after page load), otherwise the
   *  native `title` tooltip is shown.
   **/
  export let title
</script>

{#if title}<sup data-toggle="tooltip" {title}><i class="far fa-question-circle"></i></sup>{/if}
