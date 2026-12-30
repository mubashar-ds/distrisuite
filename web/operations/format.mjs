const grouped = new Intl.NumberFormat("en-US");
export const number = value => grouped.format(BigInt(value));
export const signed = value => (BigInt(value) > 0n ? "+" : "") + number(value);

export function money(currency, value) {
  const [whole, fraction = ""] = value.split(".");
  const digits = fraction.replace(/0+$/, "").padEnd(2, "0");
  return currency + " " + number(whole) + "." + digits;
}

const clocks = new Map();
export function timestamp(value, zone = Intl.DateTimeFormat().resolvedOptions().timeZone) {
  if (!clocks.has(zone)) clocks.set(zone,new Intl.DateTimeFormat("en-GB",{
    timeZone:zone,day:"2-digit",month:"short",year:"numeric",
    hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23",timeZoneName:"shortOffset"
  }));
  // Display only. Keep the original API string for audit, sorting and filters.
  return clocks.get(zone).format(new Date(value));
}

export const title = text => text[0].toUpperCase() + text.slice(1);
