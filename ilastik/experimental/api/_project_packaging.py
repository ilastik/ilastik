"""Plan and publish a relocatable copy of a saved ilastik project."""

import ctypes
import errno
import os
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import h5py
from pydantic import Field, ValidationError

from ilastik import isVersionCompatible
from ilastik.applets.dataSelection.opDataSelection import (
    FilesystemDatasetInfo,
    ProjectInternalDatasetInfo,
    resolve_dataset_url,
)
from ilastik.experimental import parser
from ilastik.experimental.parser.types.base import (
    ABSOLUTE_CLASS,
    RELATIVE_CLASS,
    DatasetInfo,
    ILPBase,
    deserialize_string_from_h5,
)
from lazyflow.graph import Graph
from lazyflow.operators.ioOperators import OpInputDataReader
from lazyflow.utility.io_util.OMEZarrStore import OMEZarrStore
from lazyflow.utility.io_util.multiscaleStore import DEFAULT_SCALE_KEY
from lazyflow.utility.pathHelpers import PathComponents, isUrl, lsH5N5, splitPath, uri_to_Path

_PROJECT_TYPES = {
    "Pixel Classification": parser.PixelClassificationProject,
    "AutocontextTwoStage": parser.AutocontextProject,
    "Trainable Domain Adaptation (Local)": parser.TrainableDomainAdaptationProject,
    "Trainable Domain Adaptation (Local) (beta)": parser.TrainableDomainAdaptationProject,
    "Neural Network Classification (Local)": parser.NeuralNetworkClassificationProject,
    "Object Classification (from binary image)": parser.ObjectClassificationFromSegmentationProject,
    "Object Classification (from label image)": parser.ObjectClassificationFromLabelImageProject,
    "Object Classification (from prediction image)": parser.ObjectClassificationFromProbabilitiesProject,
    "Automatic Tracking Workflow (Conservation Tracking) from binary image": parser.ConservationTrackingFromBinaryProject,
    "Automatic Tracking Workflow (Conservation Tracking) from prediction image": (
        parser.ConservationTrackingFromPredictionProject
    ),
    "Animal Conservation Tracking Workflow from Binary Image": parser.AnimalConservationTrackingFromBinaryProject,
    "Animal Conservation Tracking Workflow from Prediction Image": (
        parser.AnimalConservationTrackingFromPredictionProject
    ),
    "Structured Learning Tracking Workflow from binary image": parser.StructuredTrackingFromBinaryProject,
    "Structured Learning Tracking Workflow from prediction image": parser.StructuredTrackingFromPredictionProject,
}
_INTERNAL_CLASS = "ProjectInternalDatasetInfo"
_URL_CLASS = "MultiscaleUrlDatasetInfo"
_LEGACY_URL_CLASS = "UrlDatasetInfo"


class ProjectPackageError(ValueError):
    """A project or destination cannot be packaged."""


class ProjectPackageCancelled(Exception):
    """Packaging was cancelled before publication."""


@dataclass(frozen=True)
class _File:
    source: Path
    target: Path
    size: int
    signature: tuple[int, ...]

    @classmethod
    def inspect(cls, source: Path, target: Path) -> "_File":
        stamp = source.stat()
        if not stat.S_ISREG(stamp.st_mode):
            raise ProjectPackageError(f"Expected a regular file at {source}")
        with source.open("rb"):
            pass
        return cls(source, target, stamp.st_size, _file_signature(stamp))

    def matches(self, stamp: os.stat_result) -> bool:
        # Reading the original may change its access timestamp.
        return self.signature == _file_signature(stamp)


def _file_signature(stamp: os.stat_result) -> tuple[int, ...]:
    return stamp.st_dev, stamp.st_ino, stamp.st_mode, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


@dataclass(frozen=True)
class _Link:
    lane: str
    role: str
    text: str
    dataset_class: str
    mirror_url: bool = False
    members: tuple[str, ...] = ()
    recovered_axis: str | None = None

    @property
    def group(self) -> str:
        return f"Input Data/infos/{self.lane}/{self.role}"


class _LinkUpdate(ILPBase):
    """The only fields packaging changes in a dataset record."""

    file_path: str | None = Field(default=None, serialization_alias="filePath")
    dataset_class: str | None = Field(default=None, serialization_alias="__class__")
    url: str | None = None
    sequence_axis: str | None = None


@dataclass(frozen=True)
class ProjectPackageSource:
    """The inspected source and destination-relative mapping, independent of the export location."""

    files: tuple[_File, ...]
    directories: tuple[Path, ...]
    links: tuple[_Link, ...]
    remote_urls: tuple[str, ...]
    source_directories: tuple[Path, ...]

    @property
    def project_file(self) -> Path:
        return self.files[0].source

    def plan(self, export_location: Path, folder_name: str) -> "ProjectPackagePlan":
        destination = _destination(export_location, folder_name, self.source_directories)
        return ProjectPackagePlan(self, destination)


@dataclass(frozen=True)
class ProjectPackagePlan:
    source: ProjectPackageSource
    destination: Path

    @property
    def preview(self) -> tuple[Path, ...]:
        """Return the planned file paths rooted at the selected folder name."""
        return tuple(self.destination.name / file.target for file in self.source.files)


_INVALID_NAME = re.compile(r'[\x00-\x1f<>:"/\\|?*\[\];]')
_DEVICE_NAME = re.compile(r"(?i)(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])")


def _valid_name(name: str) -> bool:
    return (
        bool(name)
        and not _INVALID_NAME.search(name)
        and not name.endswith((" ", "."))
        and not _DEVICE_NAME.fullmatch(name.split(".", 1)[0].rstrip())
    )


def _safe_name(name: str) -> str:
    clean = _INVALID_NAME.sub("_", name).strip(" .") or "data"
    stem, suffix = os.path.splitext(clean)
    if not _valid_name(clean):
        stem = f"_{stem}"
    # Leave room for a sequence prefix and a collision suffix within a 255-byte name.
    stem = stem.encode("utf-8")[:180].decode("utf-8", errors="ignore")
    suffix = suffix.encode("utf-8")[:30].decode("utf-8", errors="ignore")
    return f"{stem}{suffix}".rstrip(" .")


def _unique_name(name: str, occupied: set[str]) -> str:
    stem, suffix = os.path.splitext(name)
    candidate = name
    counter = 2
    while candidate.casefold() in occupied:
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    occupied.add(candidate.casefold())
    return candidate


def _destination(export_location: Path, name: str, source_directories: tuple[Path, ...]) -> Path:
    if not _valid_name(name) or len(name.encode("utf-16-le")) // 2 > 255:
        raise ProjectPackageError("Enter a valid name for a single project folder.")
    try:
        parent = Path(export_location).resolve(strict=True)
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise ProjectPackageError(f"The export location is not a writable folder: {parent}")
        if any(parent.is_relative_to(directory) for directory in source_directories):
            raise ProjectPackageError("Choose an export location outside the source data stores.")
        if hasattr(os, "pathconf") and len(os.fsencode(name)) > os.pathconf(parent, "PC_NAME_MAX") > 0:
            raise ProjectPackageError("The project folder name is too long for the export location.")
        destination = parent / name
        if os.path.lexists(destination):
            raise ProjectPackageError(f"The destination already exists: {destination}")
        return destination
    except OSError as exc:
        raise ProjectPackageError(f"Cannot use export location {export_location}: {exc}") from exc


@contextmanager
def _open_project(path: Path) -> Iterator[h5py.File]:
    if path.suffix.lower() != ".ilp" or not path.is_file():
        raise ProjectPackageError(f"Select an existing .ilp project file: {path}")
    try:
        _check_project_lock(path)
        project = h5py.File(path, "r")
    except OSError as exc:
        reason = str(exc).lower()
        if exc.errno == errno.EAGAIN or any(
            word in reason for word in ("lock file", "already open for write", "sharing violation")
        ):
            raise ProjectPackageError(
                f"The project file is locked. Close it in the other ilastik instance: {path}"
            ) from exc
        raise ProjectPackageError(f"Cannot read project file {path}: {exc}") from exc
    with project:
        if project.mode != "r":
            raise ProjectPackageError(f"The project file is locked. Close the open project: {path}")
        yield project


def _check_project_lock(path: Path) -> None:
    # An HDF5 read handle can coexist with other read handles. Probe for an
    # exclusive lock on a read-only descriptor to detect those open projects too.
    with path.open("rb") as source:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(source.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(source.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise ProjectPackageError(
                    f"The project file is locked. Close it in the other ilastik instance: {path}"
                ) from exc
            raise


def _group(parent: h5py.Group, name: str) -> h5py.Group:
    if isinstance(parent.get(name, getlink=True), h5py.HardLink):
        group = parent[name]
        if isinstance(group, h5py.Group):
            return group
    raise ProjectPackageError(f"Unsupported or missing input record {parent.name.rstrip('/')}/{name}")


def _input_records(project: h5py.File) -> Iterator[tuple[str, str, h5py.Group]]:
    data = _group(project, "Input Data")
    for name in project:
        if name == "Input Data" or not isinstance(project.get(name, getlink=True), h5py.HardLink):
            continue
        other = project[name]
        if isinstance(other, h5py.Group) and ("Role Names" in other or ("infos" in other and "local_data" in other)):
            raise ProjectPackageError(f"Unsupported additional input group: {other.name}")
    if "Role Names" not in data:
        raise ProjectPackageError("This project uses an unsupported input data layout without role names.")
    infos = _group(data, "infos")
    for lane in infos:
        slots = _group(infos, lane)
        for role in slots:
            yield lane, role, _group(slots, role)


def _parse_project(project: h5py.File, path: Path, workflow: str):
    project_type = _PROJECT_TYPES[workflow]
    version = _read_text(project, "ilastikVersion") or "0.5"
    if not isVersionCompatible(version):
        raise ProjectPackageError(f"Unsupported ilastik project version: {version}")
    try:
        return project_type.model_validate(project, context={"ilp_file": path})
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_context=False, include_input=False)[0]
        location = error["loc"]
        details = f"{'/'.join(map(str, location))}: {error['msg']}"
        if len(location) >= 4 and location[:2] == ("Input Data", "infos"):
            group = project.get(f"Input Data/infos/{location[2]}/{location[3]}")
            if isinstance(group, h5py.Group) and (link := _read_text(group, "filePath")):
                details = f"{details} ({link})"
        raise ProjectPackageError(f"Cannot deserialize the {workflow} project. {details}") from exc
    except Exception as exc:
        raise ProjectPackageError(f"Cannot deserialize the {workflow} project: {exc}") from exc


def _read_text(group: h5py.Group, field: str) -> str | None:
    if field not in group:
        return None
    return deserialize_string_from_h5(group[field])


def _dataset_class(info: DatasetInfo) -> str | None:
    if info.classname is not None:
        return info.classname
    if info.location == "ProjectInternal":
        return _INTERNAL_CLASS
    if info.location == "FileSystem":
        return _LEGACY_URL_CLASS if isUrl(info.file_path_text or "") else ABSOLUTE_CLASS
    return None


def _validate_hdf5_dataset(project: h5py.File, dataset: h5py.Dataset, ancestors: frozenset[str] = frozenset()) -> None:
    if not isinstance(dataset, h5py.Dataset) or dataset.file != project or dataset.external:
        raise ProjectPackageError("The selected HDF5 input must be a dataset stored inside its container.")
    if dataset.name in ancestors:
        raise ProjectPackageError(f"The HDF5 virtual dataset {dataset.name} refers back to itself.")
    if dataset.is_virtual:
        for source in dataset.virtual_sources():
            if source.file_name != ".":
                raise ProjectPackageError(f"The HDF5 virtual dataset {dataset.name} requires {source.file_name}.")
            _validate_hdf5_dataset(project, project[source.dset_name], ancestors | {dataset.name})


def _reader_metadata(path: str, sequence_axis: str | None = None):
    reader = OpInputDataReader(graph=Graph(), SequenceAxis=sequence_axis)
    try:
        reader.FilePath.setValue(path)
        if not reader.Output.ready():
            raise ProjectPackageError("The input reader could not open this dataset.")
        return reader.Output.meta.copy()
    finally:
        reader.cleanUp()


def _filesystem_members(text: str, project_path: Path) -> list[str]:
    if not text or any(isUrl(part) for part in splitPath(text)):
        raise ProjectPackageError("Expected a filesystem path.")
    members = FilesystemDatasetInfo.expand_path(text, cwd=str(project_path.parent), require_all_matches=True)
    if not members:
        raise ProjectPackageError("The path does not match any input datasets.")
    if len({PathComponents(member).extension for member in members}) > 1:
        raise ProjectPackageError("The linked stack contains mixed file formats.")
    return members


def _check_file_dependencies(members: list[str]) -> None:
    for member in members:
        components = PathComponents(member)
        path = Path(components.externalPath)
        if components.extension.lower() in (".json", ".dvidvol"):
            raise ProjectPackageError(f"The input format can reference separate data: {path}")
        if FilesystemDatasetInfo.pathIsHdf5(path):
            with h5py.File(path, "r") as container:
                selector = components.internalPath
                if selector is None:
                    datasets = lsH5N5(container)
                    if len(datasets) != 1:
                        raise ProjectPackageError(f"Expected a single dataset or a dataset selector in {path}")
                    selector = datasets[0]["name"]
                _validate_hdf5_dataset(container, container[selector])


def _stacking_axis(members: list[str], info: DatasetInfo) -> str | None:
    if len(members) == 1 or info.sequence_axis:
        return info.sequence_axis

    # Older saves omitted the axis. Recover it only if the stored metadata
    # identifies a unique stack that the reader can reproduce.
    path_list = os.path.pathsep.join(members)
    saved_axes = [tag.key for tag in info.axistags]
    matches = []
    exact_matches = []
    for axis in dict.fromkeys(saved_axes):
        try:
            meta = _reader_metadata(path_list, axis)
        except Exception:
            continue
        if meta.shape == info.shape:
            matches.append(axis)
            if list(meta.getAxisKeys()) == saved_axes:
                exact_matches.append(axis)
    matches = exact_matches or matches
    if len(matches) != 1:
        raise ProjectPackageError("The stacking axis is missing and cannot be recovered from the saved input metadata.")
    return matches[0]


def _local_store(url: str, working_scale: str | int = DEFAULT_SCALE_KEY) -> tuple[Path, Path]:
    store = OMEZarrStore(url)
    if working_scale not in (DEFAULT_SCALE_KEY, "", 0):
        if not isinstance(working_scale, str):
            raise ProjectPackageError(f"Unsupported local store scale {working_scale!r}.")
        # Match the reader's selection of the saved scale, including multi-image stores.
        selected = store if working_scale in store.multiscale else OMEZarrStore(url, working_scale)
        selected.get_shape(working_scale)
    if any(Path(scale).anchor or ".." in Path(scale).parts for scale in store.multiscale):
        raise ProjectPackageError("The multiscale store refers to data outside the store.")
    multiscale_root = uri_to_Path(store.base_uri)
    # An image in a plate or labels group may be below the store's root.
    root = next(
        (p for p in (multiscale_root, *multiscale_root.parents) if p.suffix.lower() == ".zarr"), multiscale_root
    )
    selected = uri_to_Path(url).relative_to(root)
    return root, selected


def _is_http_url(url: str) -> bool:
    parsed = urlsplit(url.removeprefix("precomputed://"))
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


class _SourceScanner:
    def __init__(self, path: Path, roles: list[str], check_cancel: Callable[[], None]):
        self.path = path
        self.check_cancel = check_cancel
        self.files = [_File.inspect(path, Path(_safe_name(path.name)))]
        self.directories: set[Path] = set()
        self.source_directories: set[Path] = set()
        role_names: set[str] = set()
        self.roles = {role: _unique_name(_safe_name(role.replace(".", "_")), role_names) for role in roles}
        self.names: dict[Path, set[str]] = {}
        self.mapped: dict[tuple[Path, str, str], Path] = {}
        self.links: list[_Link] = []
        self.remote_urls: list[str] = []

    def scan(self, lane: str, role: str, group: h5py.Group, info: DatasetInfo) -> None:
        text = info.file_path_text or ""
        try:
            target_dir = Path("input_data") / self.roles[role]
            kind = _dataset_class(info)
            if kind == _INTERNAL_CLASS:
                embedded = ProjectInternalDatasetInfo.from_h5_group(group)
                _validate_hdf5_dataset(group.file, embedded.dataset)
            elif kind in (ABSOLUTE_CLASS, RELATIVE_CLASS):
                self._filesystem(lane, role, target_dir, info)
            elif kind in (_URL_CLASS, _LEGACY_URL_CLASS):
                if _is_http_url(text):
                    self.remote_urls.append(text)
                elif kind == _URL_CLASS and text.startswith("file:"):
                    root, selected = _local_store(resolve_dataset_url(text, self.path), info.working_scale)
                    target = self._map(root, target_dir) / selected
                    relative_uri = f"file:{quote(target.as_posix())}"
                    self.links.append(_Link(lane, role, relative_uri, kind, mirror_url="url" in group))
                else:
                    raise ProjectPackageError("Unsupported dataset URL.")
            else:
                raise ProjectPackageError(f"Unsupported dataset type: {kind or info.location or '(unknown)'}")
        except ProjectPackageCancelled:
            raise
        except Exception as exc:
            raise ProjectPackageError(
                f"{lane}, role {role!r}, input {text or info.inner_path or '(unknown)'!r}: {exc}"
            ) from exc

    def _filesystem(self, lane: str, role: str, target_dir: Path, info: DatasetInfo) -> None:
        members = _filesystem_members(info.file_path_text or "", self.path)
        _check_file_dependencies(members)
        axis = _stacking_axis(members, info)
        _reader_metadata(os.path.pathsep.join(members), axis)
        components = [PathComponents(member) for member in members]
        externals = tuple(dict.fromkeys(part.externalPath for part in components))
        if len(components) == 1 and Path(externals[0]).is_dir() and not FilesystemDatasetInfo.pathIsN5(externals[0]):
            root, selected = _local_store(Path(externals[0]).as_uri())
            target = (self._map(root, target_dir) / selected).as_posix()
            self.links.append(_Link(lane, role, target, RELATIVE_CLASS, members=(target,)))
            return
        # The loader sorts the rewritten links again. Number the distinct
        # containers in a stack so that renaming cannot reorder its slices.
        prefixes = (
            {path: f"{lane}_{index:0{len(str(len(externals)))}d}_" for index, path in enumerate(externals)}
            if len(externals) > 1
            else {}
        )
        targets = {path: self._map(Path(path), target_dir, prefixes.get(path, "")) for path in externals}
        links = tuple(targets[part.externalPath].as_posix() + (part.internalPath or "") for part in components)
        recovered_axis = axis if axis != info.sequence_axis else None
        self.links.append(
            _Link(lane, role, os.path.pathsep.join(links), RELATIVE_CLASS, members=links, recovered_axis=recovered_axis)
        )

    def _map(self, source: Path, target_dir: Path, prefix: str = "") -> Path:
        key = target_dir, source.as_posix(), prefix
        if key in self.mapped:
            return self.mapped[key]
        name = _unique_name(prefix + _safe_name(source.name), self.names.setdefault(target_dir, set()))
        target = target_dir / name
        if source.is_dir():
            self._store_tree(source, target, frozenset())
        else:
            self.files.append(_File.inspect(source, target))
        self.mapped[key] = target
        return target

    def _store_tree(self, source: Path, target: Path, ancestors: frozenset[Path]) -> None:
        self.check_cancel()
        resolved = source.resolve(strict=True)
        if resolved in ancestors:
            raise ProjectPackageError(f"Symbolic link cycle in data store: {source}")
        if not any(resolved.is_relative_to(parent) for parent in ancestors):
            self.source_directories.add(resolved)
        self.directories.add(target)
        names: set[str] = set()
        for child in sorted(source.iterdir(), key=lambda p: p.name):
            self.check_cancel()
            name = child.name
            # Store metadata names its members, so only the store root can be renamed.
            if not _valid_name(name) or name.casefold() in names:
                raise ProjectPackageError(f"The data store contains a nonportable name: {child}")
            names.add(name.casefold())
            if child.is_dir():
                self._store_tree(child, target / name, ancestors | {resolved})
            else:
                self.files.append(_File.inspect(child, target / name))

    def result(self) -> ProjectPackageSource:
        return ProjectPackageSource(
            tuple(self.files),
            tuple(sorted(self.directories)),
            tuple(self.links),
            tuple(dict.fromkeys(self.remote_urls)),
            tuple(sorted(self.source_directories)),
        )


def _inspect_project(project: h5py.File, path: Path, check_cancel: Callable[[], None]) -> ProjectPackageSource:
    check_cancel()
    workflow = _read_text(project, "workflowName")
    if workflow not in _PROJECT_TYPES:
        raise ProjectPackageError(f"Unsupported project workflow: {workflow or '(unknown)'}")
    records = list(_input_records(project))
    for lane, role, group in records:
        if any(not isinstance(group.get(name, getlink=True), h5py.HardLink) for name in group):
            raise ProjectPackageError(f"{lane}, role {role!r} contains a nonlocal input record.")
    parsed = _parse_project(project, path, workflow)
    roles = parsed.input_data.role_names
    if len(set(roles)) != len(roles):
        raise ProjectPackageError("The project contains duplicate input roles.")
    scanner = _SourceScanner(path, roles, check_cancel)
    for lane, role, group in records:
        check_cancel()
        info = parsed.input_data.infos[lane][role]
        if info is not None:
            if role not in scanner.roles:
                raise ProjectPackageError(f"{lane}, role {role!r} is not declared (input {info.file_path_text!r}).")
            scanner.scan(lane, role, group, info)
    return scanner.result()


def inspect_project_for_packaging(
    project_file: str | Path, *, cancelled: Callable[[], bool] = lambda: False
) -> ProjectPackageSource:
    """Read the input records of an unlocked project and inventory all required local files."""
    path = Path(project_file).expanduser().absolute()
    with _open_project(path) as project:
        return _checked_source(project, path, lambda: _check_cancelled(cancelled))


def _checked_source(project: h5py.File, path: Path, check_cancel: Callable[[], None]) -> ProjectPackageSource:
    try:
        return _inspect_project(project, path, check_cancel)
    except (ProjectPackageError, ProjectPackageCancelled):
        raise
    except Exception as exc:
        raise ProjectPackageError(f"Cannot inspect project {path}: {exc}") from exc


def _check_cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise ProjectPackageCancelled()


def _copy_file(file: _File, target: Path, copied: Callable[[int], None], check_cancel: Callable[[], None]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with file.source.open("rb") as source, target.open("xb") as destination:
        # Windows fstat does not provide the filesystem's device/file identifiers.
        opened_stamp = file.source.stat() if os.name == "nt" else os.fstat(source.fileno())
        if not file.matches(opened_stamp):
            raise ProjectPackageError(f"The source changed since preview: {file.source}")
        while chunk := source.read(4 * 1024 * 1024):
            check_cancel()
            destination.write(chunk)
            copied(len(chunk))
        if not file.matches(file.source.stat()):
            raise ProjectPackageError(f"The source changed while it was being copied: {file.source}")


def _relink_project(path: Path, links: tuple[_Link, ...], check_cancel: Callable[[], None]) -> None:
    if not links:
        return
    with h5py.File(path, "r+") as project:
        for link in links:
            check_cancel()
            group = project[link.group]
            update = _LinkUpdate(
                file_path=link.text if _read_text(group, "filePath") != link.text else None,
                dataset_class=link.dataset_class if _read_text(group, "__class__") != link.dataset_class else None,
                url=link.text if link.mirror_url and _read_text(group, "url") != link.text else None,
                sequence_axis=link.recovered_axis,
            )
            if update.model_dump(exclude_none=True):
                update.model_dump_hdf5(group, exclude_none=True)
            try:
                if link.members:
                    axis = _read_text(group, "sequence_axis")
                    members = _filesystem_members(link.text, path)
                    expected = [(path.parent / member).as_posix() for member in link.members]
                    if members != expected:
                        raise ProjectPackageError("The rewritten link resolves to a different set or order of files.")
                    _check_file_dependencies(members)
                    _reader_metadata(os.path.pathsep.join(members), axis)
                else:
                    url = resolve_dataset_url(link.text, path)
                    scale = group["working_scale"][()] if "working_scale" in group else DEFAULT_SCALE_KEY
                    if isinstance(scale, bytes):
                        scale = scale.decode("utf-8")
                    root, _ = _local_store(url, scale)
                    if not root.resolve().is_relative_to(path.parent):
                        raise ProjectPackageError("The rewritten link resolves outside the package.")
            except Exception as exc:
                raise ProjectPackageError(
                    f"Cannot verify {link.lane}, role {link.role!r}, input {link.text!r}: {exc}"
                ) from exc


def _publish_directory(staging: Path, destination: Path) -> None:
    """Atomically rename a directory, failing if the target already exists."""
    if os.name == "nt":
        os.rename(staging, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        # AT_FDCWD, RENAME_NOREPLACE
        result = libc.renameat2(-100, os.fsencode(staging), -100, os.fsencode(destination), 1)
    elif sys.platform == "darwin":
        # RENAME_EXCL
        result = libc.renamex_np(os.fsencode(staging), os.fsencode(destination), 4)
    else:
        raise ProjectPackageError("Atomic package publication is unavailable on this platform.")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


def export_project_package(
    plan: ProjectPackagePlan,
    *,
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[str, int], None] = lambda _message, _percent: None,
) -> Path:
    """Revalidate the preview, copy to a sibling staging directory and publish it."""
    source = plan.source
    path = source.project_file
    destination = plan.destination

    def check_cancel() -> None:
        _check_cancelled(cancelled)

    check_cancel()
    progress("Checking the project and destination", 0)
    if source.plan(destination.parent, destination.name) != plan:
        raise ProjectPackageError("The export location changed since preview.")
    with _open_project(path) as project:
        current = _checked_source(project, path, check_cancel)
        if current != source:
            raise ProjectPackageError("The project or its inputs changed since preview. Select the source again.")
        check_cancel()
        staging = Path(tempfile.mkdtemp(prefix=".ilastik-package-", dir=destination.parent))
        try:
            for directory in source.directories:
                check_cancel()
                (staging / directory).mkdir(parents=True, exist_ok=True)

            total = sum(file.size for file in source.files)
            written = 0
            percent = 0
            for file in source.files:
                check_cancel()

                def copied(size: int) -> None:
                    nonlocal written, percent
                    written += size
                    current_percent = 95 * written // max(total, 1)
                    if current_percent != percent:
                        progress(f"Copying {file.target}", current_percent)
                        percent = current_percent

                _copy_file(file, staging / file.target, copied, check_cancel)

            progress("Checking the packaged input links", 95)
            _relink_project(staging / source.files[0].target, source.links, check_cancel)
            check_cancel()
            _publish_directory(staging, destination)
        except BaseException as exc:
            try:
                shutil.rmtree(staging)
            except OSError as cleanup_error:
                raise ProjectPackageError(
                    f"{exc or 'Packaging cancelled'}. Could not remove staging folder {staging}: {cleanup_error}"
                ) from exc
            raise
    progress("Package exported", 100)
    return destination
