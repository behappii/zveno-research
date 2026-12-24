export function validate(html: string, marker: string) {
  return marker.length > 0 && html.includes(marker)
    && [...html.matchAll(/SITE_[0-9]+_END/g)].every(match => match[0] === marker);
}
