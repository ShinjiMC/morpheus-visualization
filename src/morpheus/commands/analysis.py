import os
import logging
import json
import shutil
from pathlib import Path
from typing import Tuple, List
from contextlib import contextmanager

from morpheus.analysis.util.subject import AnalysisRepo
from morpheus.analysis.tools import TacocoRunner
from morpheus.analysis.tools import MethodParserRunner
from morpheus.analysis.tools import ProjectBuilder
from morpheus.database.models import Commit, Project
from morpheus.config import Config
from morpheus.database.util import row2dict

logger = logging.getLogger(__name__)


@contextmanager
def _create_log_file(output_path: Path, commit_sha: str, log_name: str):
    log_dir = output_path / "logs" / commit_sha
    log_dir.mkdir(parents=True, exist_ok=True)

    log_filepath = log_dir / f"{log_name}.log"

    # Usamos 'w' para sobrescribir en cada ejecución limpia
    with open(log_filepath, "w") as log_file:
        yield log_file


def run_analysis(url, output_path: Path, current, tags, commits, add_install=False):
    # Ensure output path exists
    output_path.mkdir(parents=True, exist_ok=True)

    with AnalysisRepo(url) as repo:
        project_name = repo.get_project_name()
        logger.info("Project: %s", project_name)

        # Initialize Project in DB structure if needed (logic handled by caller usually, but struct setup here)
        project = Project(project_name=project_name)
        project_base_dir = output_path / project_name
        project_base_dir.mkdir(parents=True, exist_ok=True)
        
        with open(project_base_dir / "project.json", 'w') as f:
            f.write(json.dumps(row2dict(project)))

        if Config.TACOCO_HOME is None or Config.PARSER_HOME is None:
            logger.error("Please provide root folder of TACOCO and/or the Method Parser.")
            exit(1)

        commits_list: List[Commit] = []
        match (current, tags, commits):
            case (True, _, _):
                commits_list = [repo.get_current_commit()]
            case (_, tags, _) if tags is not None:
                commits_list = repo.iterate_tagged_commits(tags)
            case (_, _, commits) if commits is not None:
                commits_list = repo.iterate_commits(commits)
            case _:
                raise RuntimeError("The run was misconfigured...")

        for commit in commits_list:
            logger.info("[INFO] Analyze commit: %s", commit.sha)

            with _create_log_file(project_base_dir, commit.sha, "tacoco") as tacoco_log, \
                 _create_log_file(project_base_dir, commit.sha, "builder") as builder_log:

                try:
                    builder = ProjectBuilder.get_builder(repo).set_log_path(builder_log)
                except Exception as e:
                    logger.error("Project builder not found for %s: %s", commit.sha, e)
                    continue

                tacoco_runner = TacocoRunner(repo, output_path, Config.TACOCO_HOME, log_file=tacoco_log)
                parser_runner = MethodParserRunner(repo, output_path, Config.PARSER_HOME)

                try:
                    _analysis(repo, builder, tacoco_runner, parser_runner, output_path, add_install)
                except Exception as exc:
                    logger.error('Analysis for %s failed...', commit.sha)
                    logger.error('Exception: %s', exc)
                    # No continue here? Depends if you want to stop or proceed. Usually proceed.
                    continue


def _analysis(repo: AnalysisRepo, builder: ProjectBuilder, tacoco_runner: TacocoRunner, parser_runner: MethodParserRunner, output_path: Path, add_install: bool) -> Tuple[str|None, str|None]:
    # Clean previous run state in the repo
    repo.clean()

    commit: Commit = repo.get_current_commit()
    # Define specific commit output path
    commit_output_path = output_path / repo.get_project_name() / commit.sha

    try:
        # 1. Compile
        builder.clean()

        if add_install:
            tacoco_runner.install()

        tacoco_runner.compile()
        tacoco_runner.test_compile()

    except Exception as e:
        logger.error("Error during compilation/installation: %s", e)
        raise

    try:
        # 2. Run Analysis Tools
        parser_runner.run()
        tacoco_runner.run()
    except Exception as e:
        logger.error("Error during tool execution: %s", e)
        # Clean up partial results to avoid bad data ingestion
        if commit_output_path.exists():
            shutil.rmtree(commit_output_path)
        raise

    # 3. Save Metadata
    if not commit_output_path.exists():
         commit_output_path.mkdir(parents=True, exist_ok=True)

    with open(commit_output_path / "commits.json", 'w') as f:
        f.write(json.dumps(row2dict(commit)))

    logger.info("Build and Analysis successful for %s", commit.sha)
    
    return (
        "methods.json",
        "coverage.json"
    )