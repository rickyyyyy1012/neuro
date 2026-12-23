//! Where Neuro's folder is.

use std::env;
use std::path::{Path, PathBuf};

const MARKER: &str = "core/companion_service.py";

/// `NEURO_ROOT`, else the first folder above the exe that has the service in it, else the project the exe was built from.
/// The error is a text for the user.
pub fn find_root() -> Result<PathBuf, String> {
    let chosen = env::var_os("NEURO_ROOT").filter(|value| !value.is_empty()).map(PathBuf::from);
    let exe = env::current_exe().unwrap_or_default();
    root_from(chosen, &exe, Path::new(env!("CARGO_MANIFEST_DIR")))
}

fn root_from(chosen: Option<PathBuf>, exe: &Path, project: &Path) -> Result<PathBuf, String> {
    if let Some(folder) = chosen {
        // Not another folder instead: that could be a Neuro with other data.
        return if is_root(&folder) {
            std::path::absolute(&folder).map_err(|error| format!("NEURO_ROOT cannot be used: {error}"))
        } else {
            Err(format!("NEURO_ROOT is set to {}, but there is no {MARKER} in it.", folder.display()))
        };
    }
    exe.ancestors()
        .chain(project.ancestors())
        .skip(1)
        .find(|folder| is_root(folder))
        .map(Path::to_path_buf)
        .ok_or_else(|| {
            format!("Neuro's folder was not found. Set the environment variable NEURO_ROOT to the one that has {MARKER}.")
        })
}

fn is_root(folder: &Path) -> bool {
    folder.join(MARKER).is_file()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;

    fn neuro_in(folder: &Path) -> PathBuf {
        std::fs::create_dir_all(folder.join("core")).unwrap();
        std::fs::write(folder.join(MARKER), "").unwrap();
        folder.to_path_buf()
    }

    #[test]
    fn the_environment_variable_wins_and_is_never_replaced_by_another_folder() {
        let temp = TempDir::new();
        let (above, chosen) = (neuro_in(&temp.path().join("a")), neuro_in(&temp.path().join("b")));
        let exe = above.join("desktop/neuro.exe");
        assert_eq!(root_from(Some(chosen.clone()), &exe, &above), Ok(chosen));
        let problem = root_from(Some(temp.path().join("nothing")), &exe, &above).unwrap_err();
        assert!(problem.contains("NEURO_ROOT is set to"), "{problem}");
    }

    #[test]
    fn the_nearest_folder_above_the_exe_comes_before_the_project() {
        let temp = TempDir::new();
        let outer = neuro_in(&temp.path().join("neuro"));
        let worktree = neuro_in(&outer.join("worktrees/app"));
        let exe = worktree.join("desktop/src-tauri/target/release/neuro.exe");
        assert_eq!(root_from(None, &exe, &outer.join("desktop/src-tauri")), Ok(worktree));
    }

    #[test]
    fn an_exe_that_was_moved_away_uses_the_project() {
        let temp = TempDir::new();
        let project = neuro_in(&temp.path().join("neuro"));
        let exe = temp.path().join("elsewhere/neuro.exe");
        assert_eq!(root_from(None, &exe, &project.join("desktop/src-tauri")), Ok(project));
    }

    #[test]
    fn no_folder_at_all_is_a_problem_with_a_way_out() {
        let temp = TempDir::new();
        let problem = root_from(None, &temp.path().join("neuro.exe"), &temp.path().join("gone/src-tauri")).unwrap_err();
        assert!(problem.contains("NEURO_ROOT"), "{problem}");
    }
}
