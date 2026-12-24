import argparse
import json

from app.ai.contract import Trace
from app.ai.demo import Demo
from app.ai.live import Live, RequestBudget, build_index
from app.ai.local import Local
from app.config import settings
from app.evaluation import OUT, report
from app.knowledge import index_documents
from app.seed import TOPICS, seed
from app.triage import audit


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed")
    commands.add_parser("check-qwen")
    commands.add_parser("audit-qwen")
    idx = commands.add_parser("index")
    idx.add_argument("--paid", action="store_true")
    ev = commands.add_parser("eval")
    ev.add_argument("--mode", choices=["demo", "local", "live"], default="demo")
    ev.add_argument("--strategies", default="baseline,rag")
    ev.add_argument("--dataset", choices=["dev", "check"], default="check")
    args = parser.parse_args()
    if args.command == "seed":
        seed()
    elif args.command == "audit-qwen":
        if settings.ai_mode != "local":
            parser.error("Нужен AI_MODE=local")
        print(audit(Local()))
    elif args.command == "check-qwen":
        if settings.ai_mode != "local":
            parser.error("Нужен AI_MODE=local")
        trace = Trace()
        # В карточке модель получает и тему, и описание.
        result = Local().analyze("\n".join(TOPICS[0]), "rag", trace)
        print(result.model_dump_json(indent=2))
        if not (
            result.action == "draft"
            and result.category == "auth"
            and result.priority == "high"
            and "auth-v42-s32" in result.source_ids
        ):
            parser.error("Модель ответила, но результат не соответствует контрольной заявке.")
        unknown = Local().analyze("Выгрузка мигает фиолетовым, код QX-778", "rag", Trace())
        print(unknown.model_dump_json(indent=2))
        if unknown.action not in {"clarify", "escalate"} or unknown.source_ids:
            parser.error("Нельзя советовать действия без подтверждающего материала.")
        print("Qwen 2.5 7B · обе проверки пройдены")
    elif args.command == "index":
        index_documents()
        if args.paid:
            if settings.ai_mode != "live":
                parser.error("Сначала настройте AI_MODE=live")
            info = build_index(RequestBudget(settings, Trace()))
            OUT.mkdir(exist_ok=True, parents=True)
            (OUT / "live-index.json").write_text(json.dumps(info), encoding="utf-8")
            print(info)
    else:
        strategies = args.strategies.split(",")
        allowed = {"baseline", "rag", "agent"} if args.mode == "live" else {"baseline", "rag"}
        if not set(strategies) <= allowed or len(set(strategies)) != len(strategies):
            parser.error("Неподдерживаемая стратегия")
        if args.mode != "demo" and settings.ai_mode != args.mode:
            parser.error(f"Сначала настройте AI_MODE={args.mode}")
        provider = {"demo": Demo, "local": Local, "live": Live}[args.mode]()
        print(report(args.mode, provider, strategies, args.dataset))


if __name__ == "__main__":
    main()
