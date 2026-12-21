stato[key] = {
            "nome": item.get("nome", ""),
            "corpo_idrico": item.get("fiume", ""),
            "sensore": item.get("sensore", ""),
            "soglia": new_level,
            "val": value,
            "ora": item.get("ora", ""),
            "s1": thresholds["s1"],
            "s2": thresholds["s2"],
            "s3": thresholds["s3"],
        }
        processed += 1

    if ask_status:
        if status_rows:
            send_telegram(
                "<b>📊 Stato monitoraggio</b>\n\n"
                + "\n".join(status_rows[:100])
                + (f"\n\n…altre {len(status_rows) - 100} stazioni." if len(status_rows) > 100 else "")
            )
        else:
            send_telegram("Nessuna stazione trovata con i filtri attuali.")

    save_json(STATE_FILE, stato)
    save_json(PREF_FILE, prefs)

    if first_run:
        send_telegram(
            "🤖 <b>Diagnostica monitoraggio idrico</b>\n"
            f"• {html_escape(veneto_status)}\n"
            f"• {html_escape(fvg_status)}\n"
            f"• Sensori elaborati: <b>{processed}</b>\n"
            "• Tipi di corpo idrico: fiumi, torrenti, laghi, invasi, "
            "lagune e maree, se pubblicati dalle fonti."
        )


if __name__ == "__main__":
    main()
