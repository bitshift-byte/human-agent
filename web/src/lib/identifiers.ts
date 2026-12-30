const isAsciiLetterOrDigit = (ch: string) =>
  (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z") || (ch >= "0" && ch <= "9");

export function isSessionId(value: string) {
  return value.length > 0 && value.length <= 64 &&
    [...value].every((ch) => isAsciiLetterOrDigit(ch) || ch === "-" || ch === "_");
}

export function isNamedId(value: string, limit: number, punctuation: string) {
  return value.length > 0 && value.length <= limit && isAsciiLetterOrDigit(value[0]) &&
    [...value].every((ch) => isAsciiLetterOrDigit(ch) || punctuation.includes(ch));
}

export function isPositiveBudget(value: string) {
  const fields = value.split(".");
  return fields.length <= 2 && fields.every((field) =>
    field.length > 0 && field.length <= 8 && [...field].every((ch) => ch >= "0" && ch <= "9")
  ) && Number(value) > 0;
}
