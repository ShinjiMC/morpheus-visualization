"""
Script for running tacoco on a project
"""
import logging
import subprocess
import os
import re
from pathlib import Path
from morpheus.analysis.util.subject import AnalysisRepo
from morpheus.database.models.repository import Commit

logger = logging.getLogger(__name__)

class TacocoRunner():

    def __init__(self, repo: AnalysisRepo, output_dir: Path, tacoco_path: str, jdk: str = "13", log_file=subprocess.DEVNULL):
        self.__repo = repo
        self.project_path = repo.get_project_directory()
        self.tacoco_path = tacoco_path
        self.project_name = self.__repo.get_project_name()
        self.file_output_dir = output_dir / self.project_name
        self.log_file = log_file

    def install(self):
        logger.info("[TACOCO] start installer on: %s", self.project_path)
        # Use clean install and skip everything unnecessary
        cmd = "mvn clean install -Drat.skip=true -DskipTests -Dmaven.javadoc.skip=true -Dsurefire.skip=true"
        if self.__run_command(cmd) != 0:
            raise RuntimeError("'mvn install' failed...")
        return self

    def compile(self):
        logger.info("[TACOCO] start compiler on: %s", self.project_path)
        cmd = "mvn compile -Drat.skip=true"
        if self.__run_command(cmd) != 0:
             raise RuntimeError("'mvn compile' failed...")
        return self

    def test_compile(self):
        logger.info("[TACOCO] start test-compiler on: %s", self.project_path)
        cmd = "mvn test-compile -Drat.skip=true"
        if self.__run_command(cmd) != 0:
            raise RuntimeError("'mvn test-compile' failed...")
            
        logger.info("[TACOCO] Generating classpath file (tacoco.cp)...")
        cmd_cp = "mvn dependency:build-classpath -Dmdep.outputFile=tacoco.cp -DincludeScope=test"
        if self.__run_command(cmd_cp) != 0:
             raise RuntimeError("'mvn dependency:build-classpath' failed...")

        self.__patch_classpath_file()
        self.__verify_compilation()

        return self

    def __patch_classpath_file(self):
        cp_path = Path(self.project_path) / "tacoco.cp"
        
        try:
            if not cp_path.exists():
                logger.error("tacoco.cp not found, skipping patch.")
                return

            with open(cp_path, 'r') as f:
                content = f.read().strip().replace('\n', '').replace('\r', '')

            abs_project_path = Path(self.project_path).resolve()
            prefixes = [
                str(abs_project_path / "target" / "test-classes"),
                str(abs_project_path / "target" / "classes"),
            ]
            
            # --- DETECCIÓN INTELIGENTE ---
            
            # Caso 1: Proyecto Moderno (JUnit 5 / Jupiter)
            if "junit-jupiter" in content or "org.junit.jupiter" in content:
                logger.info("[TACOCO] JUnit 5 detected.")
                # Necesitamos el launcher para ejecutar tests JUnit 5 programáticamente
                launcher_jar = self.__find_latest_jar("org/junit/platform/junit-platform-launcher", "junit-platform-launcher")
                if launcher_jar:
                    prefixes.append(str(launcher_jar))
                    logger.info(f"[TACOCO] Injected: {launcher_jar.name} (Enabling JUnit 5 Platform)")
                else:
                    logger.warning("[TACOCO] CRITICAL: JUnit 5 detected but 'junit-platform-launcher' missing in .m2")

                # NO inyectamos Vintage ni JUnit 4 aquí para evitar conflictos de versiones (Classpath Pollution)
                # commons-dbcp2 falla si inyectamos junit-vintage viejo con jupiter nuevo.

            # Caso 2: Proyecto Legacy (JUnit 4 / Vintage)
            else:
                logger.info("[TACOCO] Legacy JUnit 4 detected (or no JUnit 5 found).")
                
                # A. Vintage Engine (Permite correr JUnit 3/4 sobre la plataforma moderna si existiera)
                vintage_jar = self.__find_latest_jar("org/junit/vintage/junit-vintage-engine", "junit-vintage-engine")
                if vintage_jar:
                    prefixes.append(str(vintage_jar))
                    logger.info(f"[TACOCO] Injected: {vintage_jar.name}")

                # B. Force JUnit 4.12+ (Requerido por Vintage)
                junit4_jar = self.__find_compatible_junit4()
                if junit4_jar:
                    prefixes.append(str(junit4_jar))
                    logger.info(f"[TACOCO] Injected: {junit4_jar.name} (Ensuring JUnit 4 exists)")

                    # C. Force Hamcrest (Solo si inyectamos JUnit 4, ya que las versiones viejas lo separaron)
                    hamcrest_jar = self.__find_latest_jar("org/hamcrest/hamcrest-core", "hamcrest-core")
                    if hamcrest_jar:
                        prefixes.append(str(hamcrest_jar))
                        logger.info(f"[TACOCO] Injected: {hamcrest_jar.name} (Fixing NoClassDefFoundError)")

            # Reconstruir Classpath
            if content:
                new_content = ":".join(prefixes) + ":" + content
            else:
                new_content = ":".join(prefixes)
            
            with open(cp_path, 'w') as f:
                f.write(new_content)
                
            logger.info("[TACOCO] Patched tacoco.cp successfully.")
            
        except Exception as e:
            logger.warning(f"[TACOCO] Could not patch tacoco.cp: {e}")

    def __version_key(self, path: Path):
        """
        Convierte el nombre de la carpeta (versión) en una tupla de enteros para ordenar correctamente.
        Ejemplo: '1.14.1' -> (1, 14, 1). 
        Esto asegura que 1.14.1 sea MAYOR que 1.6.0.
        """
        try:
            # Extraer solo números y puntos del nombre de la carpeta (ignorando -SNAPSHOT, -RC, etc para el sort simple)
            name = path.name.replace("-SNAPSHOT", "").replace("-RC", "")
            # Buscar patrón numérico simple
            parts = re.findall(r'\d+', name)
            return tuple(int(p) for p in parts)
        except:
            return (0, 0, 0)

    def __find_latest_jar(self, path_fragment, artifact_id):
        """Finds the SEMANTIC latest version of a jar in local .m2"""
        try:
            m2_repo = Path.home() / ".m2" / "repository" / path_fragment
            if m2_repo.exists():
                # Filtrar directorios válidos
                dirs = [d for d in m2_repo.iterdir() if d.is_dir() and not d.name.startswith('.')]
                
                # ORDENAR usando la llave semántica, no alfabética
                versions = sorted(dirs, key=self.__version_key)
                
                if versions:
                    latest = versions[-1]
                    jar_name = f"{artifact_id}-{latest.name}.jar"
                    full_path = latest / jar_name
                    if full_path.exists():
                        return full_path
            return None
        except Exception:
            return None

    def __find_compatible_junit4(self):
        """Finds JUnit 4.12 or newer"""
        try:
            m2_repo = Path.home() / ".m2" / "repository" / "junit" / "junit"
            if not m2_repo.exists(): return None

            valid_versions = []
            for d in m2_repo.iterdir():
                if d.is_dir() and (d.name.startswith("4.1") or d.name.startswith("5.")):
                    valid_versions.append(d)
            
            if valid_versions:
                latest = sorted(valid_versions, key=self.__version_key)[-1]
                return latest / f"junit-{latest.name}.jar"
            return None
        except Exception:
            return None

    def __verify_compilation(self):
        test_classes_dir = Path(self.project_path) / "target" / "test-classes"
        if not test_classes_dir.exists():
            logger.error(f"[DIAGNOSTIC] CRITICAL: {test_classes_dir} does not exist!")
            return

        count = 0
        for root, dirs, files in os.walk(test_classes_dir):
            for file in files:
                if file.endswith(".class"):
                    count += 1
        logger.info(f"[DIAGNOSTIC] Found {count} compiled classes in target/test-classes.")

    def __run_command(self, cmd):
        logger.info("[TACOCO] Run command: %s", cmd)
        my_env = os.environ.copy()
        result = subprocess.run(
            cmd, 
            cwd=self.project_path, 
            shell=True, 
            env=my_env,
            stderr=self.log_file, 
            stdout=self.log_file
        )
        return result.returncode

    def run(self):
        if self.__run_tacoco_coverage() != 0:
            logger.error("Unable to obtain coverage...")
            raise RuntimeError("Unable to obtain coverage...")

        if self.__run_tacoco_analysis() != 0:
            logger.error("Unable to analyse exec file...")
            raise RuntimeError("Unable to analyse exec file...")

        if self.__run_tacoco_reader() != 0:
            logger.error("Unable to convert to readable format...")
            raise RuntimeError("Unable to convert to readable format...")
        
        return 0

    def __run_tacoco_coverage(self, debug=False):
        logging.info("[TACOCO] start coverage... %s", self.project_path)

        commit: Commit = self.__repo.get_current_commit()
        path = (self.file_output_dir / commit.sha).resolve()
        abs_sut_path = Path(self.project_path).resolve()

        run_tacoco_coverage_cmd = f"""
        mvn exec:java \
            -Plauncher \
            -Dtacoco.sut={abs_sut_path} \
            -Dtacoco.home={self.tacoco_path} \
            -Dtacoco.project=coverage \
            -Dtacoco.outdir={path} \
            -Danalyzer.opts="configs/tacoco-analyzer.config" \
        """

        if debug:
            run_tacoco_coverage_cmd += " -Dtacoco.debug"

        result = subprocess.run(run_tacoco_coverage_cmd, cwd=self.tacoco_path, stderr=self.log_file, stdout=self.log_file, shell=True)

        if result.returncode != 0:
            raise RuntimeError(f"Command failed to run: {run_tacoco_coverage_cmd}")

        return 0

    def __run_tacoco_analysis(self):
        logging.info("[TACOCO] analyze coverage file: %s", self.project_path)

        commit: Commit = self.__repo.get_current_commit()
        coverage_exec_path = (self.file_output_dir / commit.sha / "coverage.exec").resolve()
        coverage_json_path = (self.file_output_dir / commit.sha / "coverage.json").resolve()
        
        run_tacoco_analysis_cmd = f"""
        mvn exec:java \
            -Panalyzer \
            -Dtacoco.sut={self.project_path} \
            -Dtacoco.exec={coverage_exec_path} \
            -Dtacoco.json={coverage_json_path}
        """

        result = subprocess.run(run_tacoco_analysis_cmd, cwd=self.tacoco_path, stderr=self.log_file, stdout=self.log_file, shell=True)
        if result.returncode != 0:
                raise RuntimeError(f"Command failed to run: {run_tacoco_analysis_cmd}")

        return 0

    def __run_tacoco_reader(self):
        logging.info("[TACOCO] convert coverage to json: %s", self.project_path)

        commit: Commit = self.__repo.get_current_commit()
        coverage_json_path = (self.file_output_dir / commit.sha / "coverage.json").resolve()

        run_tacoco_reader_cmd = f"""
        mvn exec:java \
            -Preader \
            -Dtacoco.json={coverage_json_path}
        """

        result = subprocess.run(run_tacoco_reader_cmd, cwd=self.tacoco_path, stderr=self.log_file, stdout=self.log_file, shell=True)
        if result.returncode != 0:
            raise RuntimeError(f"Command failed to run: {run_tacoco_reader_cmd}")

        return 0