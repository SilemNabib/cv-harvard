// Cover letter entry point. build.py uses it when an application folder has a
// letter.yaml; the letter shares the CV's header and language.

#import "template/resolve.typ": resolve-letter
#import "template/harvard.typ": harvard-letter

#let letter = resolve-letter(yaml("/letter.yaml"), yaml("/variant.yaml"), yaml("data/profile.yaml"))

#show: harvard-letter.with(letter)

// Read by build.py to export Markdown and to warn when the letter exceeds one page.
#metadata(letter) <letter>
#context [#metadata(counter(page).final().first()) <page-count>]
