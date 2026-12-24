"""Run recovery without a configured dashboard or access to Docker."""
import argparse
import getpass

from app.recovery import Recovery


def main():
    from app.engine import BackupEngine
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloud", action="store_true")
    parser.add_argument("--archive")
    parser.add_argument("--password-file")
    args = parser.parse_args()
    engine = BackupEngine()
    reader = Recovery(engine)
    if not args.archive:
        print("\n".join(reader.catalog(args.cloud)))
        return
    if args.password_file:
        with open(args.password_file) as secret:
            password = secret.read().rstrip("\r\n")
    else:
        password = getpass.getpass("Archive password: ")
    print(reader.prepare(args.archive, args.cloud, password))


if __name__ == "__main__":
    main()
