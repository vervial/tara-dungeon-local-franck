// Only format values explicitly supplied in public engine events.
function signed(value) {
  return `${value > 0 ? "+" : ""}${value}`;
}

export function eventTitle(event) {
  switch (event.type) {
    case "entered":
      return `Entered chamber ${event.room}`;
    case "player_attack":
      return `${event.weapon}: ${event.damage} damage · rolled ${event.die}`;
    case "spell_damage":
      return `Spell hit: ${event.damage} damage · rolled ${event.die}`;
    case "health_loss":
      return event.amount === 0
        ? "Armor absorbs the blow"
        : `You lost ${event.amount} HP`;
    case "enemy_attack":
      return event.damage === 0
        ? `Enemy attack absorbed by armor · rolled ${event.die}`
        : `Enemy attack: ${event.damage} damage · rolled ${event.die}`;
    case "cast":
      return `Cast ${event.spell} · ${event.cost} MP`;
    case "defend":
      return "You take a defensive stance";
    case "dodged":
      return `${event.defender === "player" ? "You" : "Enemy"} dodged`;
    case "door_attempt":
      return `Door ${event.method}: ${event.success ? "succeeded" : "failed"}`;
    case "skill_check":
      return `${event.attribute} check: ${event.die} + ${event.bonus} vs ${event.difficulty} · ${event.success ? "success" : "failure"}`;
    case "potion_consumed": {
      const effect = event.effect || {};
      return `Potion ${effect.effect}: ${signed(effect.magnitude)}${effect.duration === null && effect.effect === "power" ? " · rest of episode" : effect.duration ? ` · ${effect.duration} rounds` : ""}`;
    }
    case "identified": {
      const item = event.item || {};
      return `Identified: ${item.effect} potion ${signed(item.magnitude)}${item.duration === null && item.effect === "power" ? " · rest of episode" : item.duration ? ` · ${item.duration} rounds` : ""}`;
    }
    case "hazard_resolved":
      return `${event.hazard_kind === "ledge" ? "Ledge" : "Trap"} resolved`;
    case "cache_found":
      return "You found a hidden cache";
    case "passage_clear":
      return "The passage is clear";
    case "invisibility_check":
      return event.detected
        ? "Enemies detect you despite invisibility"
        : "You slip in unseen";
    case "clue":
      return `Clue: ${event.message}`;
    case "exit":
      return `Expedition ended${event.reason ? `: ${event.reason}` : ""}`;
    case "action":
      return `You chose ${String(event.request?.action || "an invalid action").replaceAll("_", " ")}`;
    default:
      return event.message || event.reason || event.type.replaceAll("_", " ");
  }
}
