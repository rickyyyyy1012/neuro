import { restartBot, restartService } from "./native";
import { store } from "./settings";

const RESTART = { service: restartService, bot: restartBot };

/** Restart or start it. Rejects with a text for the user. What waited for this restart in the settings is no longer listed there. */
export async function restart(target: keyof typeof RESTART): Promise<void> {
  await RESTART[target]();
  store.set(({ restarts: { [target]: _, ...others } }) => ({ restarts: others }));
}
