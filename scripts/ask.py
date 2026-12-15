import sys

from equity_research import db
from equity_research.router import answer
from scripts.run_research import print_run

USAGE = 'usage: python scripts/ask.py "question" [total_budget] [--companies a,b] [--periods FY27Q1,FY27Q2]'


def main() -> None:
    arguments = sys.argv[1:]
    if not arguments:
        sys.exit(USAGE)
    question = arguments[0]
    total_budget = 60
    companies = []
    periods = []
    position = 1
    while position < len(arguments):
        argument = arguments[position]
        if argument.isdigit():
            total_budget = int(argument)
            position += 1
        elif argument in ["--companies", "--periods"] and position + 1 < len(arguments):
            values = arguments[position + 1].split(",")
            if argument == "--companies":
                companies = values
            else:
                periods = values
            position += 2
        else:
            sys.exit(USAGE)
    db.create_db()
    result = answer(question, companies, periods, total_budget)
    print("routing:", result["routing"])
    if result["reply"]:
        print(result["reply"])
    if result["table"]:
        print(result["table"])
    if result["run"] is not None:
        print_run(result["run"])


if __name__ == "__main__":
    main()
