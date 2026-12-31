// Turns the YAML data and a variant into one plain document: a single language,
// only the selected entries, in the selected order. The PDF layout (harvard.typ)
// and the Markdown export (build.py) both render this result.

#let labels = (
  en: (
    profile: "Professional Profile",
    experience: "Work Experience",
    education: "Education",
    projects: "Projects",
    certifications: "Certifications",
    skills: "Skills",
    languages: "Languages",
    links: "Highlights / Links / Portfolio",
    present: "Present",
    phone: "Phone",
    email: "Email",
    months: ("January", "February", "March", "April", "May", "June", "July",
      "August", "September", "October", "November", "December"),
  ),
  es: (
    profile: "Perfil profesional",
    experience: "Experiencia laboral",
    education: "Educación",
    projects: "Proyectos",
    certifications: "Certificaciones",
    skills: "Habilidades",
    languages: "Idiomas",
    links: "Destacados / Enlaces / Portafolio",
    present: "Presente",
    phone: "Teléfono",
    email: "Correo",
    months: ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
      "agosto", "septiembre", "octubre", "noviembre", "diciembre"),
  ),
)

// Accepts plain text or { en: ..., es: ... } and returns the text for `lang`.
#let localize(value, lang) = {
  if type(value) != dictionary { return value }
  assert(lang in value, message: "Missing '" + lang + "' translation in: " + repr(value))
  value.at(lang)
}

#let find-by-id(items, id, kind) = {
  let found = items.filter(item => item.id == id)
  assert(found.len() == 1, message: "Unknown " + kind + " id: " + id)
  found.first()
}

// A variant picks an entry as "some-id" or as { id: some-id, bullets: [...] }.
#let choice-id(choice) = if type(choice) == dictionary { choice.id } else { choice }

// "2025-02" becomes "02.2025"; "2027" stays "2027".
#let format-date(date) = str(date).split("-").rev().join(".")

#let entry-date(entry, lang) = {
  if "date" in entry { return format-date(entry.date) }
  if "start" not in entry { return none }
  let end = entry.at("end", default: none)
  let end-text = if end == none { labels.at(lang).present } else { format-date(end) }
  format-date(entry.start) + " – " + end-text
}

#let resolve-entry(choice, items, kind, lang) = {
  let entry = find-by-id(items, choice-id(choice), kind)
  let all-bullets = entry.at("bullets", default: ())
  // A bullet is picked as "some-id", or as { id: some-id, text: ... } to reword
  // it for this variant. The id says which fact the new text is based on.
  let bullets = if type(choice) == dictionary and "bullets" in choice {
    choice.bullets.map(pick => {
      let bullet = find-by-id(all-bullets, choice-id(pick), "bullet")
      if type(pick) == dictionary and "text" in pick { pick.text } else { localize(bullet.text, lang) }
    })
  } else {
    all-bullets.map(bullet => localize(bullet.text, lang))
  }
  (
    title: localize(entry.title, lang),
    subtitle: localize(entry.at("subtitle", default: none), lang),
    date: entry-date(entry, lang),
    url: entry.at("url", default: none),
    bullets: bullets,
  )
}

// A skill is plain text, or { id: ..., label: { en: ..., es: ... } } when it
// needs translating. A variant selects skills by that text or id.
#let skill-id(item) = if type(item) == dictionary { item.id } else { item }
#let skill-label(item, lang) = if type(item) == dictionary { localize(item.label, lang) } else { item }

#let resolve-skill-group(choice, groups, lang) = {
  let group = find-by-id(groups, choice-id(choice), "skill group")
  let available = group.at("items")
  let items = if type(choice) == dictionary and "items" in choice {
    choice.at("items").map(wanted => {
      let found = available.filter(item => skill-id(item) == wanted)
      assert(found.len() == 1, message: "Unknown skill: " + wanted)
      found.first()
    })
  } else {
    available
  }
  (
    label: localize(group.label, lang),
    items: items.map(item => skill-label(item, lang)),
  )
}

// In a variant's skills list, "languages" (or { id: languages, items: [...] })
// adds a line built from data/languages.yaml, as the Harvard format does.
#let resolve-languages(choice, languages, lang) = {
  assert(languages.len() > 0, message: "The variant uses 'languages', but data/languages.yaml is missing or empty")
  let ids = if type(choice) == dictionary and "items" in choice { choice.at("items") } else {
    languages.map(language => language.id)
  }
  (
    label: labels.at(lang).languages,
    items: ids.map(id => {
      let language = find-by-id(languages, id, "language")
      localize(language.name, lang) + " (" + localize(language.level, lang) + ")"
    }),
  )
}

// The summary is picked by key, or as { id: key, text: ... } to reword it.
#let resolve-summary(choice, summaries, lang) = {
  let key = choice-id(choice)
  assert(key in summaries, message: "Unknown profile summary: " + key)
  if type(choice) == dictionary and "text" in choice { choice.text } else { localize(summaries.at(key), lang) }
}

#let resolve-contact(profile, lang) = {
  let strings = labels.at(lang)
  (
    (label: none, text: localize(profile.location, lang), url: none),
    (label: strings.phone, text: profile.phone, url: none),
    (label: strings.email, text: profile.email, url: "mailto:" + profile.email),
    ..profile.contact_links.map(item => (label: none, text: item.label, url: item.url)),
  )
}

#let resolve(variant, data) = {
  let lang = variant.lang
  assert(lang in labels, message: "Unsupported language: " + lang)
  let strings = labels.at(lang)
  let profile = data.profile

  let resolve-section(kind) = {
    let content = if kind == "profile" {
      (text: resolve-summary(variant.profile, profile.summaries, lang))
    } else if kind == "skills" {
      assert(
        data.skills.all(group => group.id != "languages"),
        message: "The skill group id 'languages' is reserved for data/languages.yaml",
      )
      (groups: variant.skills.map(choice => if choice-id(choice) == "languages" {
        resolve-languages(choice, data.languages, lang)
      } else {
        resolve-skill-group(choice, data.skills, lang)
      }))
    } else if kind == "links" {
      (links: profile.links)

    } else {
      (entries: variant.at(kind).map(choice => resolve-entry(choice, data.at(kind), kind, lang)))
    }
    (kind: kind, title: strings.at(kind)) + content
  }

  (
    lang: lang,
    name: profile.name,
    contact: resolve-contact(profile, lang),
    sections: variant.sections.map(resolve-section),
  )
}

// "2027-01-08" becomes "January 8, 2027" or "8 de enero de 2027".
#let long-date(date, lang) = {
  let (year, month, day) = str(date).split("-").map(int)
  let month-name = labels.at(lang).months.at(month - 1)
  if lang == "es" { str(day) + " de " + month-name + " de " + str(year) } else {
    month-name + " " + str(day) + ", " + str(year)
  }
}

// A cover letter is written for one job, so its text is used as is, in the
// variant's language unless the letter sets its own `lang`.
#let resolve-letter(letter, variant, profile) = {
  let lang = letter.at("lang", default: variant.lang)
  assert(lang in labels, message: "Unsupported language: " + lang)
  (
    lang: lang,
    name: profile.name,
    contact: resolve-contact(profile, lang),
    date: long-date(letter.date, lang),
    to: letter.at("to", default: ()),
    greeting: letter.greeting,
    body: letter.body,
    closing: letter.closing,
  )
}
